/* Fail-closed AF_UNIX framed hook transport shim for Eutectic. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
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

#define MAX_FRAME_BYTES 65536u
#define TIMEOUT_MS 2000

static uint8_t g_req_buf[4u + MAX_FRAME_BYTES + 1u];
static uint8_t g_rsp_buf[MAX_FRAME_BYTES + 1u];

static int64_t monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (int64_t)ts.tv_sec * 1000 + (int64_t)(ts.tv_nsec / 1000000L);
}

static int wait_fd(int fd, short events, int64_t deadline_ms) {
    for (;;) {
        int64_t rem = deadline_ms - monotonic_ms();
        if (rem <= 0) return -1;
        struct pollfd pfd = {fd, events, 0};
        int rc = poll(&pfd, 1, (int)(rem > TIMEOUT_MS ? TIMEOUT_MS : rem));
        if (rc < 0) { if (errno == EINTR) continue; return -1; }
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
        if (n > 0) { sent += (size_t)n; continue; }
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
        if (n > 0) { got += (size_t)n; continue; }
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

static int validate_socket_path(const char *sock_path, size_t max_len) {
    if (sock_path == NULL || sock_path[0] == '\0') return -1;
    size_t path_len = strlen(sock_path);
    if (path_len == 0 || path_len >= max_len || sock_path[path_len - 1] == '/') return -1;
    char dir_buf[sizeof(((struct sockaddr_un *)0)->sun_path)];
    const char *slash = strrchr(sock_path, '/');
    if (slash == NULL) {
        dir_buf[0] = '.'; dir_buf[1] = '\0';
    } else if (slash == sock_path) {
        dir_buf[0] = '/'; dir_buf[1] = '\0';
    } else {
        size_t dir_len = (size_t)(slash - sock_path);
        while (dir_len > 1 && sock_path[dir_len - 1] == '/') dir_len--;
        memcpy(dir_buf, sock_path, dir_len);
        dir_buf[dir_len] = '\0';
    }
    uid_t uid = getuid();
    struct stat dir_st, sock_st;
    if (lstat(dir_buf, &dir_st) != 0 || !S_ISDIR(dir_st.st_mode) ||
        dir_st.st_uid != uid || (dir_st.st_mode & 0777) != 0700) return -1;
    if (lstat(sock_path, &sock_st) != 0 || !S_ISSOCK(sock_st.st_mode) ||
        sock_st.st_uid != uid) return -1;
    return 0;
}

static int emit_fail_closed(int fd) {
    static const uint8_t msg[] =
        "{\"decision\":\"deny\",\"continue\":false,\"reason\":\"eutectic transport fail-closed\"}\n";
    if (fd >= 0) close(fd);
    (void)write_all(STDOUT_FILENO, msg, sizeof(msg) - 1u, -1);
    return 0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    const char *sock_path =
        (argc > 1 && argv[1][0] != '\0') ? argv[1] : getenv("EUTECTIC_SOCKET_PATH");
    struct sockaddr_un addr;
    if (validate_socket_path(sock_path, sizeof(addr.sun_path)) != 0) return emit_fail_closed(-1);
    size_t total = 0;
    for (;;) {
        ssize_t n = read(STDIN_FILENO, g_req_buf + 4u + total, (MAX_FRAME_BYTES + 1u) - total);
        if (n > 0) { total += (size_t)n; if (total > MAX_FRAME_BYTES) return emit_fail_closed(-1); }
        else if (n == 0) break;
        else if (errno != EINTR) return emit_fail_closed(-1);
    }
    if (total == 0) return emit_fail_closed(-1);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return emit_fail_closed(-1);
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) != 0) return emit_fail_closed(fd);
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, sock_path, strlen(sock_path) + 1u);
    int64_t deadline_ms = monotonic_ms() + TIMEOUT_MS;
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        if (errno != EINPROGRESS && errno != EAGAIN) return emit_fail_closed(fd);
        int so_err = 0;
        socklen_t so_len = (socklen_t)sizeof(so_err);
        if (wait_fd(fd, POLLOUT, deadline_ms) != 0 ||
            getsockopt(fd, SOL_SOCKET, SO_ERROR, &so_err, &so_len) != 0 || so_err != 0) {
            return emit_fail_closed(fd);
        }
    }
    uint32_t net_len = htonl((uint32_t)total);
    memcpy(g_req_buf, &net_len, 4u);
    if (write_all(fd, g_req_buf, 4u + total, deadline_ms) != 0) return emit_fail_closed(fd);
    uint32_t net_rsp_len = 0;
    if (read_exact(fd, (uint8_t *)&net_rsp_len, 4u, deadline_ms) != 0) return emit_fail_closed(fd);
    uint32_t rsp_len = ntohl(net_rsp_len);
    if (rsp_len == 0 || rsp_len > MAX_FRAME_BYTES ||
        read_exact(fd, g_rsp_buf, (size_t)rsp_len, deadline_ms) != 0) return emit_fail_closed(fd);
    close(fd);
    size_t s = 0, e = (size_t)rsp_len;
    while (s < e && (g_rsp_buf[s] == ' ' || g_rsp_buf[s] == '\t' || g_rsp_buf[s] == '\r' || g_rsp_buf[s] == '\n')) s++;
    while (e > s && (g_rsp_buf[e - 1u] == ' ' || g_rsp_buf[e - 1u] == '\t' || g_rsp_buf[e - 1u] == '\r' || g_rsp_buf[e - 1u] == '\n')) e--;
    if (e <= s || g_rsp_buf[s] != '{' || g_rsp_buf[e - 1u] != '}') return emit_fail_closed(-1);
    size_t out_len = (size_t)rsp_len;
    if (g_rsp_buf[out_len - 1u] != '\n') g_rsp_buf[out_len++] = '\n';
    if (write_all(STDOUT_FILENO, g_rsp_buf, out_len, -1) != 0) return emit_fail_closed(-1);
    return 0;
}
