/* Zero-lockout AF_UNIX framed hook transport shim for Eutectic (C11/POSIX). */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define MAX_FRAME_BYTES 16777216u
#define INITIAL_REQ_CAP 8192u
#define DEFAULT_TIMEOUT_MS 10000
#define MIN_TIMEOUT_MS 250
#define MAX_TIMEOUT_MS 120000
#define CONNECT_RETRY_NS 50000000L

typedef enum {
    SOCK_OK = 0,
    SOCK_OPERATIONAL_ERR = 1,
    SOCK_SECURITY_ERR = 2
} sock_validate_rc_t;

static int64_t monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (int64_t)ts.tv_sec * 1000 + (int64_t)(ts.tv_nsec / 1000000L);
}

static int resolve_timeout_ms(void) {
    const char *env = getenv("EUTECTIC_SHIM_TIMEOUT_MS");
    if (env == NULL || env[0] == '\0') return DEFAULT_TIMEOUT_MS;
    errno = 0;
    char *endptr = NULL;
    long val = strtol(env, &endptr, 10);
    if (errno != 0 || endptr == env || *endptr != '\0') return DEFAULT_TIMEOUT_MS;
    if (val < MIN_TIMEOUT_MS) return MIN_TIMEOUT_MS;
    if (val > MAX_TIMEOUT_MS) return MAX_TIMEOUT_MS;
    return (int)val;
}

static void sleep_50ms(void) {
    struct timespec req = {0, CONNECT_RETRY_NS};
    struct timespec rem = {0, 0};
    while (nanosleep(&req, &rem) != 0 && errno == EINTR) {
        req = rem;
    }
}

static int wait_fd(int fd, short events, int64_t deadline_ms) {
    for (;;) {
        int64_t rem = deadline_ms - monotonic_ms();
        if (rem <= 0) return -1;
        int timeout_arg = rem > MAX_TIMEOUT_MS ? MAX_TIMEOUT_MS : (int)rem;
        struct pollfd pfd = {fd, events, 0};
        int rc = poll(&pfd, 1, timeout_arg);
        if (rc < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (rc == 0 || (pfd.revents & POLLNVAL) != 0) return -1;
        if ((events & POLLIN) != 0) return (pfd.revents & POLLIN) != 0 ? 0 : -1;
        if ((pfd.revents & (POLLERR | POLLHUP)) != 0) return -1;
        return (pfd.revents & events) != 0 ? 0 : -1;
    }
}

static int write_all(int fd, const uint8_t *buf, size_t len, int64_t deadline_ms) {
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = write(fd, buf + sent, len - sent);
        if (n > 0) {
            sent += (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && deadline_ms >= 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            if (wait_fd(fd, POLLOUT, deadline_ms) != 0) return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

static int read_exact(int fd, uint8_t *buf, size_t len, int64_t deadline_ms) {
    size_t got = 0;
    while (got < len) {
        ssize_t n = read(fd, buf + got, len - got);
        if (n > 0) {
            got += (size_t)n;
            continue;
        }
        if (n == 0) return -1;
        if (errno == EINTR) continue;
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
            if (wait_fd(fd, POLLIN, deadline_ms) != 0) return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

static sock_validate_rc_t validate_socket_path(const char *sock_path, size_t max_len) {
    if (sock_path == NULL || sock_path[0] == '\0') return SOCK_OPERATIONAL_ERR;
    size_t path_len = strlen(sock_path);
    if (path_len == 0 || path_len >= max_len || sock_path[path_len - 1] == '/') {
        return SOCK_OPERATIONAL_ERR;
    }
    char dir_buf[sizeof(((struct sockaddr_un *)0)->sun_path)];
    const char *slash = strrchr(sock_path, '/');
    if (slash == NULL) {
        dir_buf[0] = '.';
        dir_buf[1] = '\0';
    } else if (slash == sock_path) {
        dir_buf[0] = '/';
        dir_buf[1] = '\0';
    } else {
        size_t dir_len = (size_t)(slash - sock_path);
        while (dir_len > 1 && sock_path[dir_len - 1] == '/') dir_len--;
        memcpy(dir_buf, sock_path, dir_len);
        dir_buf[dir_len] = '\0';
    }
    uid_t uid = getuid();
    struct stat dir_st;
    struct stat sock_st;
    if (lstat(dir_buf, &dir_st) != 0) {
        if (errno == ENOENT || errno == ENOTDIR) return SOCK_OPERATIONAL_ERR;
        return SOCK_SECURITY_ERR;
    }
    if (!S_ISDIR(dir_st.st_mode) || dir_st.st_uid != uid || (dir_st.st_mode & 0777) != 0700) {
        return SOCK_SECURITY_ERR;
    }
    if (lstat(sock_path, &sock_st) != 0) {
        if (errno == ENOENT) return SOCK_OPERATIONAL_ERR;
        return SOCK_SECURITY_ERR;
    }
    if (!S_ISSOCK(sock_st.st_mode) || sock_st.st_uid != uid) {
        return SOCK_SECURITY_ERR;
    }
    return SOCK_OK;
}

static int emit_security_fail_closed(int fd) {
    static const uint8_t msg[] =
        "{\"decision\":\"deny\",\"continue\":false,"
        "\"reason\":\"eutectic transport fail-closed (socket_security_validation_failed)\"}\n";
    if (fd >= 0) close(fd);
    (void)write_all(STDOUT_FILENO, msg, sizeof(msg) - 1u, -1);
    return 0;
}

static int emit_fail_closed(int fd) {
    static const uint8_t msg[] =
        "{\"decision\":\"deny\",\"continue\":false,\"reason\":\"eutectic transport fail-closed\"}\n";
    if (fd >= 0) close(fd);
    (void)write_all(STDOUT_FILENO, msg, sizeof(msg) - 1u, -1);
    return 0;
}

static int emit_fail_open(int fd, const char *reason) {
    static const uint8_t open_msg[] = "{}\n";
    static const uint8_t warn_pfx[] = "eutectic-shim: transport fallback open (";
    static const uint8_t warn_sfx[] = ")\n";
    if (fd >= 0) close(fd);
    (void)write_all(STDERR_FILENO, warn_pfx, sizeof(warn_pfx) - 1u, -1);
    if (reason != NULL && reason[0] != '\0') {
        (void)write_all(STDERR_FILENO, (const uint8_t *)reason, strlen(reason), -1);
    } else {
        static const uint8_t unk[] = "transport_error";
        (void)write_all(STDERR_FILENO, unk, sizeof(unk) - 1u, -1);
    }
    (void)write_all(STDERR_FILENO, warn_sfx, sizeof(warn_sfx) - 1u, -1);
    (void)write_all(STDOUT_FILENO, open_msg, sizeof(open_msg) - 1u, -1);
    return 0;
}

static char **parse_fallback_cmd(const char *cmd, char **out_buf) {
    *out_buf = NULL;
    if (cmd == NULL || cmd[0] == '\0') return NULL;
    size_t len = strlen(cmd);
    char *buf = (char *)malloc(len + 1u);
    if (buf == NULL) return NULL;
    size_t cap = 16u;
    char **argv = (char **)malloc(cap * sizeof(char *));
    if (argv == NULL) {
        free(buf);
        return NULL;
    }
    size_t argc = 0;
    size_t out_pos = 0;
    const char *p = cmd;
    while (*p != '\0') {
        while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
        if (*p == '\0') break;
        if (argc + 2u > cap) {
            size_t new_cap = cap * 2u;
            char **tmp = (char **)realloc(argv, new_cap * sizeof(char *));
            if (tmp == NULL) {
                free(argv);
                free(buf);
                return NULL;
            }
            argv = tmp;
            cap = new_cap;
        }
        argv[argc++] = buf + out_pos;
        int in_sq = 0;
        int in_dq = 0;
        while (*p != '\0') {
            char c = *p;
            if (!in_sq && !in_dq && (c == ' ' || c == '\t' || c == '\n' || c == '\r')) {
                break;
            }
            if (!in_dq && c == '\'') {
                in_sq = !in_sq;
                p++;
                continue;
            }
            if (!in_sq && c == '"') {
                in_dq = !in_dq;
                p++;
                continue;
            }
            if (c == '\\' && !in_sq && p[1] != '\0') {
                if (!in_dq || p[1] == '"' || p[1] == '\\') {
                    p++;
                    buf[out_pos++] = *p++;
                    continue;
                }
            }
            buf[out_pos++] = *p++;
        }
        buf[out_pos++] = '\0';
    }
    if (argc == 0) {
        free(argv);
        free(buf);
        return NULL;
    }
    argv[argc] = NULL;
    *out_buf = buf;
    return argv;
}

static int spill_stdin_and_exec(
    const uint8_t *buffered,
    size_t buffered_len,
    int stdin_eof,
    char *const *fb_argv
) {
    if (fb_argv == NULL || fb_argv[0] == NULL || fb_argv[0][0] == '\0') return -1;
    if (buffered_len == 0 && !stdin_eof) {
        execvp(fb_argv[0], fb_argv);
        return -1;
    }
    const char *tmpdir = getenv("TMPDIR");
    if (tmpdir == NULL || tmpdir[0] == '\0' || strlen(tmpdir) > 512u) {
        tmpdir = "/tmp";
    }
    size_t dir_len = strlen(tmpdir);
    while (dir_len > 1u && tmpdir[dir_len - 1u] == '/') dir_len--;
    static const char suffix[] = "/eutectic-shim-XXXXXX";
    char tmpl[512u + sizeof(suffix) + 1u];
    memcpy(tmpl, tmpdir, dir_len);
    memcpy(tmpl + dir_len, suffix, sizeof(suffix));
    int tmp_fd = mkstemp(tmpl);
    if (tmp_fd < 0) return -1;
    (void)unlink(tmpl);
    if (buffered_len > 0 && write_all(tmp_fd, buffered, buffered_len, -1) != 0) {
        close(tmp_fd);
        return -1;
    }
    if (!stdin_eof) {
        uint8_t drain_buf[8192];
        for (;;) {
            ssize_t n = read(STDIN_FILENO, drain_buf, sizeof(drain_buf));
            if (n > 0) {
                if (write_all(tmp_fd, drain_buf, (size_t)n, -1) != 0) {
                    close(tmp_fd);
                    return -1;
                }
                continue;
            }
            if (n == 0) break;
            if (errno == EINTR) continue;
            close(tmp_fd);
            return -1;
        }
    }
    if (lseek(tmp_fd, 0, SEEK_SET) != 0) {
        close(tmp_fd);
        return -1;
    }
    if (dup2(tmp_fd, STDIN_FILENO) < 0) {
        close(tmp_fd);
        return -1;
    }
    if (tmp_fd != STDIN_FILENO) close(tmp_fd);
    execvp(fb_argv[0], fb_argv);
    return -1;
}

static int handle_operational_failure(
    int sock_fd,
    const uint8_t *buffered,
    size_t buffered_len,
    int stdin_eof,
    const char *reason,
    char *const *cli_fb_argv
) {
    if (sock_fd >= 0) close(sock_fd);
    char *env_buf = NULL;
    char **env_argv = NULL;
    char *const *fb_argv = cli_fb_argv;
    if (fb_argv == NULL) {
        env_argv = parse_fallback_cmd(getenv("EUTECTIC_FALLBACK_CMD"), &env_buf);
        fb_argv = env_argv;
    }
    if (fb_argv != NULL) {
        (void)spill_stdin_and_exec(buffered, buffered_len, stdin_eof, fb_argv);
        reason = "fallback_exec_failed";
    }
    free(env_argv);
    free(env_buf);
    const char *fc = getenv("EUTECTIC_TRANSPORT_FAIL_CLOSED");
    if (fc != NULL && strcmp(fc, "1") == 0) {
        return emit_fail_closed(-1);
    }
    return emit_fail_open(-1, reason);
}

static int connect_with_retry(
    const char *sock_path,
    const struct sockaddr_un *addr,
    int64_t deadline_ms,
    int *out_fd,
    int *out_security_err
) {
    *out_fd = -1;
    *out_security_err = 0;
    for (int attempt = 0; attempt < 2; attempt++) {
        if (attempt == 1) {
            sleep_50ms();
            sock_validate_rc_t vrc = validate_socket_path(sock_path, sizeof(addr->sun_path));
            if (vrc == SOCK_SECURITY_ERR) {
                *out_security_err = 1;
                return -1;
            }
            if (vrc != SOCK_OK) return -1;
        }
        int fd = socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) return -1;
        int flags = fcntl(fd, F_GETFL, 0);
        if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) != 0) {
            close(fd);
            return -1;
        }
        int rc = connect(fd, (const struct sockaddr *)addr, (socklen_t)sizeof(*addr));
        if (rc == 0) {
            *out_fd = fd;
            return 0;
        }
        int err = errno;
        if (err == EINPROGRESS) {
            int so_err = 0;
            socklen_t so_len = (socklen_t)sizeof(so_err);
            if (wait_fd(fd, POLLOUT, deadline_ms) == 0 &&
                getsockopt(fd, SOL_SOCKET, SO_ERROR, &so_err, &so_len) == 0) {
                if (so_err == 0) {
                    *out_fd = fd;
                    return 0;
                }
                err = so_err;
            } else {
                err = ETIMEDOUT;
            }
        }
        close(fd);
        if (attempt == 0 && (err == ECONNREFUSED || err == EAGAIN) &&
            monotonic_ms() + 50 < deadline_ms) {
            continue;
        }
        return -1;
    }
    return -1;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    const char *sock_path = NULL;
    char *const *cli_fb_argv = NULL;

    if (argc > 1 && strcmp(argv[1], "--") == 0) {
        sock_path = getenv("EUTECTIC_SOCKET_PATH");
        if (argc > 2) cli_fb_argv = &argv[2];
    } else {
        sock_path = (argc > 1 && argv[1][0] != '\0') ? argv[1] : getenv("EUTECTIC_SOCKET_PATH");
        for (int i = 2; i < argc; i++) {
            if (strcmp(argv[i], "--") == 0) {
                if (i + 1 < argc) cli_fb_argv = &argv[i + 1];
                break;
            }
        }
    }

    struct sockaddr_un addr;
    sock_validate_rc_t vrc = validate_socket_path(sock_path, sizeof(addr.sun_path));
    if (vrc == SOCK_SECURITY_ERR) return emit_security_fail_closed(-1);
    if (vrc != SOCK_OK) {
        return handle_operational_failure(-1, NULL, 0u, 0, "socket_unavailable", cli_fb_argv);
    }

    size_t req_cap = INITIAL_REQ_CAP;
    uint8_t *req_buf = (uint8_t *)malloc(4u + req_cap + 1u);
    if (req_buf == NULL) {
        return handle_operational_failure(-1, NULL, 0u, 0, "oom_request_buf", cli_fb_argv);
    }

    size_t total = 0;
    int stdin_eof = 0;
    for (;;) {
        if (total == req_cap) {
            if (req_cap >= MAX_FRAME_BYTES) {
                uint8_t probe_byte = 0;
                ssize_t extra = read(STDIN_FILENO, &probe_byte, 1u);
                if (extra == 0) {
                    stdin_eof = 1;
                    break;
                }
                if (extra < 0) {
                    if (errno == EINTR) continue;
                    int rc = handle_operational_failure(
                        -1, req_buf + 4u, total, 0, "stdin_read_error", cli_fb_argv
                    );
                    free(req_buf);
                    return rc;
                }
                req_buf[4u + total] = probe_byte;
                total += 1u;
                int rc = handle_operational_failure(
                    -1, req_buf + 4u, total, 0, "frame_exceeds_max_bytes", cli_fb_argv
                );
                free(req_buf);
                return rc;
            }
            size_t new_cap = req_cap * 2u;
            if (new_cap > MAX_FRAME_BYTES) new_cap = MAX_FRAME_BYTES;
            uint8_t *grown = (uint8_t *)realloc(req_buf, 4u + new_cap + 1u);
            if (grown == NULL) {
                int rc = handle_operational_failure(
                    -1, req_buf + 4u, total, 0, "oom_request_grow", cli_fb_argv
                );
                free(req_buf);
                return rc;
            }
            req_buf = grown;
            req_cap = new_cap;
        }
        ssize_t n = read(STDIN_FILENO, req_buf + 4u + total, req_cap - total);
        if (n > 0) {
            total += (size_t)n;
        } else if (n == 0) {
            stdin_eof = 1;
            break;
        } else if (errno != EINTR) {
            int rc = handle_operational_failure(
                -1, req_buf + 4u, total, 0, "stdin_read_error", cli_fb_argv
            );
            free(req_buf);
            return rc;
        }
    }
    if (total == 0) {
        int rc = handle_operational_failure(-1, NULL, 0u, 1, "empty_stdin", cli_fb_argv);
        free(req_buf);
        return rc;
    }

    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, sock_path, strlen(sock_path) + 1u);

    int timeout_ms = resolve_timeout_ms();
    int64_t deadline_ms = monotonic_ms() + (int64_t)timeout_ms;
    int fd = -1;
    int sec_err = 0;
    if (connect_with_retry(sock_path, &addr, deadline_ms, &fd, &sec_err) != 0) {
        if (sec_err) {
            free(req_buf);
            return emit_security_fail_closed(-1);
        }
        int rc = handle_operational_failure(
            -1, req_buf + 4u, total, stdin_eof, "connect_failed", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }

    uint32_t net_len = htonl((uint32_t)total);
    memcpy(req_buf, &net_len, 4u);
    if (write_all(fd, req_buf, 4u + total, deadline_ms) != 0) {
        int rc = handle_operational_failure(
            fd, req_buf + 4u, total, stdin_eof, "write_failed", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }

    uint32_t net_rsp_len = 0;
    if (read_exact(fd, (uint8_t *)&net_rsp_len, 4u, deadline_ms) != 0) {
        int rc = handle_operational_failure(
            fd, req_buf + 4u, total, stdin_eof, "read_header_failed", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }
    uint32_t rsp_len = ntohl(net_rsp_len);
    if (rsp_len == 0 || rsp_len > MAX_FRAME_BYTES) {
        int rc = handle_operational_failure(
            fd, req_buf + 4u, total, stdin_eof, "invalid_response_length", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }

    uint8_t *rsp_buf = (uint8_t *)malloc((size_t)rsp_len + 2u);
    if (rsp_buf == NULL) {
        int rc = handle_operational_failure(
            fd, req_buf + 4u, total, stdin_eof, "oom_response_buf", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }
    if (read_exact(fd, rsp_buf, (size_t)rsp_len, deadline_ms) != 0) {
        free(rsp_buf);
        int rc = handle_operational_failure(
            fd, req_buf + 4u, total, stdin_eof, "read_body_failed", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }
    close(fd);

    size_t s = 0;
    size_t e = (size_t)rsp_len;
    while (s < e && (rsp_buf[s] == ' ' || rsp_buf[s] == '\t' || rsp_buf[s] == '\r' || rsp_buf[s] == '\n')) s++;
    while (e > s && (rsp_buf[e - 1u] == ' ' || rsp_buf[e - 1u] == '\t' || rsp_buf[e - 1u] == '\r' || rsp_buf[e - 1u] == '\n')) e--;
    if (e <= s || rsp_buf[s] != '{' || rsp_buf[e - 1u] != '}') {
        free(rsp_buf);
        int rc = handle_operational_failure(
            -1, req_buf + 4u, total, stdin_eof, "invalid_json_response", cli_fb_argv
        );
        free(req_buf);
        return rc;
    }

    size_t out_len = (size_t)rsp_len;
    if (rsp_buf[out_len - 1u] != '\n') rsp_buf[out_len++] = '\n';
    int write_rc = write_all(STDOUT_FILENO, rsp_buf, out_len, -1);
    free(rsp_buf);
    free(req_buf);
    return write_rc == 0 ? 0 : 1;
}
