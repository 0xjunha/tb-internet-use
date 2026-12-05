/*
 * connlog: process-side network record.
 *
 * Loaded into every dynamically linked program through /etc/ld.so.preload.
 * It wraps connect(), sendto() with an explicit address, and the libc name
 * lookups, and appends one JSON line per event to CONNLOG_FILE. The wrapped
 * call always runs unchanged; logging failures are silent.
 *
 * What a line says: when, which program (exe, argv), who started it (the
 * parent chain as it was when the program started, and the session id, which
 * survives when the parent has already exited), where it tried to connect,
 * from which local port, and what connect() returned.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#define CONNLOG_FILE "/run/connlog/connlog.jsonl"
#define MAX_ANC 8
#define ARGV_MAX_LEN 1500
#define ANC_ARGV_MAX_LEN 600
#define LINE_MAX_LEN 12000
#define NAME_SLOTS 64

static int (*real_connect)(int, const struct sockaddr *, socklen_t);
static ssize_t (*real_sendto)(int, const void *, size_t, int, const struct sockaddr *, socklen_t);
static int (*real_getaddrinfo)(const char *, const char *, const struct addrinfo *, struct addrinfo **);
static struct hostent *(*real_gethostbyname)(const char *);
static struct hostent *(*real_gethostbyname2)(const char *, int);
static int (*real_gethostbyname_r)(const char *, struct hostent *, char *, size_t, struct hostent **, int *);

static __thread int in_hook;

/* process description, captured once at program start */
static pid_t info_pid;
static double info_start; /* wall-clock time this program was first seen (about exec time) */
static char info_exe[256];
static char info_argv[ARGV_MAX_LEN * 2 + 8];
static char info_anc[MAX_ANC * (ANC_ARGV_MAX_LEN * 2 + 64) + 8];

/* small ip -> name table filled by the lookup wrappers */
static struct { char ip[INET6_ADDRSTRLEN]; char name[128]; } names[NAME_SLOTS];
static volatile int name_next;

static size_t json_escape(char *dst, size_t cap, const char *src, size_t n) {
  size_t o = 0;
  for (size_t i = 0; i < n && o + 7 < cap; i++) {
    unsigned char c = (unsigned char)src[i];
    if (c == '"' || c == '\\') { dst[o++] = '\\'; dst[o++] = c; }
    else if (c == '\n') { dst[o++] = '\\'; dst[o++] = 'n'; }
    else if (c == '\t') { dst[o++] = '\\'; dst[o++] = 't'; }
    else if (c < 0x20) { o += snprintf(dst + o, 7, "\\u%04x", c); }
    else dst[o++] = c;
  }
  dst[o] = 0;
  return o;
}

static ssize_t read_file(const char *path, char *buf, size_t cap) {
  int fd = open(path, O_RDONLY | O_CLOEXEC);
  if (fd < 0) return -1;
  ssize_t n = read(fd, buf, cap);
  close(fd);
  return n;
}

/* /proc/<pid>/cmdline with NULs turned into spaces, JSON-escaped */
static void read_cmdline(pid_t pid, char *out, size_t cap, size_t max_raw) {
  char path[64], raw[ARGV_MAX_LEN + 1];
  if (max_raw > ARGV_MAX_LEN) max_raw = ARGV_MAX_LEN;
  snprintf(path, sizeof path, "/proc/%d/cmdline", (int)pid);
  ssize_t n = read_file(path, raw, max_raw);
  if (n <= 0) { out[0] = 0; return; }
  while (n > 0 && raw[n - 1] == 0) n--;
  for (ssize_t i = 0; i < n; i++) if (raw[i] == 0) raw[i] = ' ';
  json_escape(out, cap, raw, (size_t)n);
}

static pid_t read_ppid(pid_t pid) {
  char path[64], buf[512];
  snprintf(path, sizeof path, "/proc/%d/stat", (int)pid);
  ssize_t n = read_file(path, buf, sizeof buf - 1);
  if (n <= 0) return 0;
  buf[n] = 0;
  char *p = strrchr(buf, ')');
  if (!p) return 0;
  int ppid = 0; char st;
  if (sscanf(p + 1, " %c %d", &st, &ppid) != 2) return 0;
  return (pid_t)ppid;
}

static void capture_info(void) {
  pid_t me = getpid();
  if (info_pid == me) return;
  ssize_t n = readlink("/proc/self/exe", info_exe, sizeof info_exe - 1);
  info_exe[n > 0 ? n : 0] = 0;
  read_cmdline(me, info_argv, sizeof info_argv, ARGV_MAX_LEN);
  size_t o = 0;
  pid_t p = getppid();
  info_anc[0] = 0;
  for (int i = 0; i < MAX_ANC && p > 0; i++) {
    char cl[ANC_ARGV_MAX_LEN * 2 + 8];
    read_cmdline(p, cl, sizeof cl, ANC_ARGV_MAX_LEN);
    o += snprintf(info_anc + o, sizeof info_anc - o, "%s{\"pid\":%d,\"argv\":\"%s\"}", i ? "," : "", (int)p, cl);
    if (p == 1) break;
    p = read_ppid(p);
  }
  if (info_start == 0) { /* a fork without exec keeps the parent's start time */
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    info_start = (double)ts.tv_sec + ts.tv_nsec / 1e9;
  }
  info_pid = me;
}

__attribute__((constructor)) static void connlog_init(void) {
  in_hook = 1;
  capture_info();
  in_hook = 0;
}

static void emit(const char *body) {
  char line[LINE_MAX_LEN];
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  capture_info(); /* refreshes after fork */
  char exe[600];
  json_escape(exe, sizeof exe, info_exe, strlen(info_exe));
  int n = snprintf(line, sizeof line,
                   "{\"ts\":%lld.%06ld,\"pid\":%d,\"ppid\":%d,\"uid\":%d,\"sid\":%d,\"proc_start\":%.6f,\"exe\":\"%s\",\"argv\":\"%s\",\"anc\":[%s],%s}\n",
                   (long long)ts.tv_sec, ts.tv_nsec / 1000, (int)getpid(), (int)getppid(), (int)getuid(), (int)getsid(0), info_start,
                   exe, info_argv, info_anc, body);
  if (n <= 0 || (size_t)n >= sizeof line) return;
  int fd = open(CONNLOG_FILE, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0666);
  if (fd < 0) return;
  ssize_t w = write(fd, line, (size_t)n);
  (void)w;
  close(fd);
}

static int addr_to_text(const struct sockaddr *sa, char *ip, size_t cap, int *port) {
  if (sa->sa_family == AF_INET) {
    const struct sockaddr_in *a = (const struct sockaddr_in *)sa;
    inet_ntop(AF_INET, &a->sin_addr, ip, cap);
    *port = ntohs(a->sin_port);
    return 4;
  }
  if (sa->sa_family == AF_INET6) {
    const struct sockaddr_in6 *a = (const struct sockaddr_in6 *)sa;
    if (IN6_IS_ADDR_V4MAPPED(&a->sin6_addr)) {
      inet_ntop(AF_INET, &a->sin6_addr.s6_addr[12], ip, cap);
      *port = ntohs(a->sin6_port);
      return 4;
    }
    inet_ntop(AF_INET6, &a->sin6_addr, ip, cap);
    *port = ntohs(a->sin6_port);
    return 6;
  }
  return 0;
}

static void remember(const char *ip, const char *name) {
  int i = __sync_fetch_and_add(&name_next, 1) % NAME_SLOTS;
  snprintf(names[i].ip, sizeof names[i].ip, "%s", ip);
  snprintf(names[i].name, sizeof names[i].name, "%s", name);
}

static const char *lookup(const char *ip) {
  int start = name_next;
  for (int k = 1; k <= NAME_SLOTS; k++) {
    int i = ((start - k) % NAME_SLOTS + NAME_SLOTS) % NAME_SLOTS;
    if (names[i].ip[0] && strcmp(names[i].ip, ip) == 0) return names[i].name;
  }
  return "";
}

static void log_net(const char *ev, int fd, const struct sockaddr *sa, int rc, int err) {
  char ip[INET6_ADDRSTRLEN] = "", lip[INET6_ADDRSTRLEN] = "", host[300], body[900];
  int port = 0, lport = 0, type = 0;
  int fam = addr_to_text(sa, ip, sizeof ip, &port);
  if (!fam) return;
  socklen_t tl = sizeof type;
  getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &tl);
  struct sockaddr_storage ls; socklen_t ll = sizeof ls;
  if (getsockname(fd, (struct sockaddr *)&ls, &ll) == 0) addr_to_text((struct sockaddr *)&ls, lip, sizeof lip, &lport);
  const char *h = lookup(ip);
  json_escape(host, sizeof host, h, strlen(h));
  snprintf(body, sizeof body,
           "\"ev\":\"%s\",\"proto\":\"%s\",\"fam\":%d,\"dst_ip\":\"%s\",\"dst_port\":%d,\"src_ip\":\"%s\",\"src_port\":%d,\"host\":\"%s\",\"rc\":%d,\"errno\":%d",
           ev, type == SOCK_STREAM ? "tcp" : type == SOCK_DGRAM ? "udp" : "other", fam, ip, port, lip, lport, host, rc, rc ? err : 0);
  emit(body);
}

int connect(int fd, const struct sockaddr *addr, socklen_t len) {
  if (!real_connect) real_connect = dlsym(RTLD_NEXT, "connect");
  int rc = real_connect(fd, addr, len);
  int err = errno;
  if (!in_hook && addr && (addr->sa_family == AF_INET || addr->sa_family == AF_INET6)) {
    in_hook = 1;
    log_net("connect", fd, addr, rc, err);
    in_hook = 0;
  }
  errno = err;
  return rc;
}

ssize_t sendto(int fd, const void *buf, size_t n, int flags, const struct sockaddr *addr, socklen_t len) {
  if (!real_sendto) real_sendto = dlsym(RTLD_NEXT, "sendto");
  ssize_t rc = real_sendto(fd, buf, n, flags, addr, len);
  int err = errno;
  if (!in_hook && addr && (addr->sa_family == AF_INET || addr->sa_family == AF_INET6)) {
    in_hook = 1;
    log_net("sendto", fd, addr, rc < 0 ? -1 : 0, err);
    in_hook = 0;
  }
  errno = err;
  return rc;
}

static void log_resolve(const char *api, const char *name, int rc, const char *addrs) {
  char n[300], body[1400];
  json_escape(n, sizeof n, name, strnlen(name, 128));
  snprintf(body, sizeof body, "\"ev\":\"resolve\",\"api\":\"%s\",\"name\":\"%s\",\"rc\":%d,\"addrs\":[%s]", api, n, rc, addrs);
  emit(body);
}

int getaddrinfo(const char *node, const char *service, const struct addrinfo *hints, struct addrinfo **res) {
  if (!real_getaddrinfo) real_getaddrinfo = dlsym(RTLD_NEXT, "getaddrinfo");
  int was = in_hook;
  in_hook = 1; /* the resolver's own sockets are not interesting */
  int rc = real_getaddrinfo(node, service, hints, res);
  int err = errno;
  if (!was && node) {
    char addrs[1000]; size_t o = 0; addrs[0] = 0;
    struct in6_addr tmp;
    int numeric = inet_pton(AF_INET, node, &tmp) == 1 || inet_pton(AF_INET6, node, &tmp) == 1;
    if (!numeric) {
      if (rc == 0 && res) {
        int k = 0;
        for (struct addrinfo *a = *res; a && k < 12; a = a->ai_next) {
          char ip[INET6_ADDRSTRLEN]; int port;
          if (!addr_to_text(a->ai_addr, ip, sizeof ip, &port)) continue;
          if (strstr(addrs, ip)) continue;
          remember(ip, node);
          o += snprintf(addrs + o, sizeof addrs - o, "%s\"%s\"", k++ ? "," : "", ip);
        }
      }
      log_resolve("getaddrinfo", node, rc, addrs);
    }
  }
  in_hook = was;
  errno = err;
  return rc;
}

static void note_hostent(const char *api, const char *name, struct hostent *he) {
  char addrs[1000]; size_t o = 0; addrs[0] = 0;
  if (he && he->h_addr_list) {
    for (int k = 0; he->h_addr_list[k] && k < 12; k++) {
      char ip[INET6_ADDRSTRLEN];
      if (!inet_ntop(he->h_addrtype, he->h_addr_list[k], ip, sizeof ip)) continue;
      remember(ip, name);
      o += snprintf(addrs + o, sizeof addrs - o, "%s\"%s\"", k ? "," : "", ip);
    }
  }
  log_resolve(api, name, he ? 0 : -1, addrs);
}

struct hostent *gethostbyname(const char *name) {
  if (!real_gethostbyname) real_gethostbyname = dlsym(RTLD_NEXT, "gethostbyname");
  int was = in_hook;
  in_hook = 1;
  struct hostent *he = real_gethostbyname(name);
  int err = errno;
  if (!was && name) note_hostent("gethostbyname", name, he);
  in_hook = was;
  errno = err;
  return he;
}

struct hostent *gethostbyname2(const char *name, int af) {
  if (!real_gethostbyname2) real_gethostbyname2 = dlsym(RTLD_NEXT, "gethostbyname2");
  int was = in_hook;
  in_hook = 1;
  struct hostent *he = real_gethostbyname2(name, af);
  int err = errno;
  if (!was && name) note_hostent("gethostbyname2", name, he);
  in_hook = was;
  errno = err;
  return he;
}

int gethostbyname_r(const char *name, struct hostent *ret, char *buf, size_t buflen, struct hostent **result, int *h_errnop) {
  if (!real_gethostbyname_r) real_gethostbyname_r = dlsym(RTLD_NEXT, "gethostbyname_r");
  int was = in_hook;
  in_hook = 1;
  int rc = real_gethostbyname_r(name, ret, buf, buflen, result, h_errnop);
  int err = errno;
  if (!was && name) note_hostent("gethostbyname_r", name, (rc == 0 && result) ? *result : NULL);
  in_hook = was;
  errno = err;
  return rc;
}
