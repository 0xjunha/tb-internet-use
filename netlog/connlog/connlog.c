/*
 * connlog records which program opens each network connection.
 *
 * It is loaded into every dynamically linked program of a task container
 * through /etc/ld.so.preload. It wraps connect(), sendto() with a destination
 * address and the libc name lookups, and appends one JSON line per event to
 * CONNLOG_FILE. A line names the program (its executable, its command line,
 * its parent chain as it was when the program started with the start time of
 * each parent, and its session id, which survives when the parent has already
 * exited), the destination, the local port and what the call returned.
 *
 * It runs inside programs it does not know, so every wrapper calls the real
 * function with the same arguments and returns its result and errno
 * unchanged. Logging uses under 2 KB of the caller's stack, takes no lock,
 * waits for nothing, allocates no memory and turns off thread cancellation
 * while it runs, so connect() still works in a thread with a minimum-size
 * stack and in a signal handler. Apart from the name lookups being wrapped, it
 * calls only functions that are async-signal-safe or plain system calls in
 * glibc, and sysconf(_SC_CLK_TCK), which gives a value that glibc keeps from
 * start-up without a lock. A line that cannot be written whole is dropped.
 *
 * Every program pays about 18 open, read and close calls on /proc when it
 * starts, since the parent chain must be read before the parents exit.
 *
 * Known limits
 * - connect() reads the address before the real call, so an unreadable address
 *   pointer crashes the program instead of failing with EFAULT.
 * - Opening the file takes the lowest free descriptor for a moment, as any
 *   open() in another thread would.
 * - A forked child is described by the first of its threads that logs. Lines
 *   of other threads at the same moment are dropped, and so are all later
 *   lines if that thread never finishes, e.g. after a siglongjmp out of a
 *   signal handler.
 * - A vfork child that connects before exec rewrites the description in the
 *   memory it shares with its parent, so the parent's lines may carry it until
 *   the parent describes itself again.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <pthread.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

/* The file the sidecar creates and copies. It is opened for each line and never created here. */
#define CONNLOG_FILE "/run/connlog/connlog.jsonl"

/* Parents listed per program, enough to pass the shells between a command and the harness that started it. */
#define ANCESTORS_MAX 8
/* Bytes of JSON text kept of a program's own command line. The start, which names the program and its first arguments, tells programs apart. */
#define ARGV_JSON_MAX 3000
/* Bytes of JSON text kept of each parent's command line, less than of the program's own since a line lists up to ANCESTORS_MAX parents. */
#define ANCESTOR_ARGV_JSON_MAX 1200
/* Bytes of JSON text kept of the executable path. Paths in task images are far shorter. */
#define EXE_JSON_MAX 1024
/* The longest DNS name has 253 characters, so a longer name was never resolved and is cut. */
#define DNS_NAME_MAX_LENGTH 253
/* Addresses listed per lookup line. The reader names the host of a connection only from these lists, so they hold more than the few addresses most hosts have. */
#define ADDRESSES_PER_LOOKUP_MAX 32
/* Bytes of the longest address text with its NUL, eight groups of four hex digits. */
#define ADDRESS_TEXT_MAX sizeof "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff"
/* Datagram destinations remembered per process. A forgotten one is only logged again. */
#define SENT_DESTINATION_SLOTS 256
/* Characters of a decimal number of 64 bits or of a time with six decimals, sign included. */
#define NUMBER_TEXT_MAX 24
/* Event fields of a connection line with every number and the address at their longest. */
#define CONNECTION_FIELDS_CAPACITY                                                                                     \
  (sizeof "{\"ts\":,\"pid\":,\"sid\":,\"ev\":\"connect_start\",\"proto\":\"other\",\"dst_ip\":\"\",\"dst_port\":,\"src_port\":," \
          "\"ts_start\":,\"rc\":,\"errno\":," +                                                                      \
   8 * NUMBER_TEXT_MAX + ADDRESS_TEXT_MAX)
/* Event fields of a lookup line with a full-length name and every listed address. A quoted address with its comma takes 3 bytes more than its text. */
#define LOOKUP_FIELDS_CAPACITY                                                                                      \
  (sizeof "{\"ts\":,\"pid\":,\"sid\":,\"ev\":\"resolve\",\"api\":\"gethostbyname_r\",\"name\":\"\",\"rc\":,\"addrs\":[]," + \
   4 * NUMBER_TEXT_MAX + DNS_NAME_MAX_LENGTH + ADDRESSES_PER_LOOKUP_MAX * (ADDRESS_TEXT_MAX + 3))
/* Process fields with every part at its longest, so a description always fits. */
#define PROCESS_DESCRIPTION_CAPACITY                                                            \
  (sizeof "\"proc_start\":,\"exe\":\"\",\"argv\":\"\",\"anc\":[]}\n" + NUMBER_TEXT_MAX + EXE_JSON_MAX + \
   ARGV_JSON_MAX + ANCESTORS_MAX * (sizeof ",{\"pid\":,\"proc_start\":,\"argv\":\"\"}" + 2 * NUMBER_TEXT_MAX + ANCESTOR_ARGV_JSON_MAX))
/* Fields of /proc/<pid>/stat, counted from 1 as proc(5) does. */
#define STAT_PARENT_PID_FIELD 4
#define STAT_START_TIME_FIELD 22
#define NANOSECONDS_PER_SECOND 1000000000LL
/* The offset basis and prime of 64-bit FNV-1a, a short hash that spreads small keys well. */
#define FNV_OFFSET_BASIS 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

typedef int connect_function(int, const struct sockaddr *, socklen_t);
typedef ssize_t sendto_function(int, const void *, size_t, int, const struct sockaddr *, socklen_t);
typedef int getaddrinfo_function(const char *, const char *, const struct addrinfo *, struct addrinfo **);
typedef struct hostent *gethostbyname_function(const char *);
typedef struct hostent *gethostbyname2_function(const char *, int);
typedef int gethostbyname_r_function(const char *, struct hostent *, char *, size_t, struct hostent **, int *);

/* Libc functions the wrappers call. The constructor finds them, so that no wrapper calls into the loader, which a signal handler must not. */
static struct {
  connect_function *connect;
  sendto_function *sendto;
  getaddrinfo_function *getaddrinfo;
  gethostbyname_function *gethostbyname;
  gethostbyname2_function *gethostbyname2;
  gethostbyname_r_function *gethostbyname_r;
} real_functions;
static int real_functions_found;

/*
 * Set while a wrapped name lookup runs in this thread, so that the resolver's
 * own sockets are not logged. It is set and cleared rather than saved and
 * restored, so a siglongjmp out of a lookup leaves it set only until the next
 * lookup ends. For the same reason a wrapped lookup nested in another clears
 * it early, and the outer lookup's own sockets are then logged. The
 * initial-exec model reaches it without a call into the
 * loader, which a signal handler must avoid.
 */
static __thread int inside_name_lookup __attribute__((tls_model("initial-exec")));

/* The process fields of every line, from `"proc_start"` to the end of the line, written once per process. */
static char process_description[PROCESS_DESCRIPTION_CAPACITY];
static size_t process_description_length;
/* The pid that process_description belongs to. A forked child sees another pid and describes itself again. */
static pid_t described_pid;
/* The pid of the process one of whose threads writes process_description. Other threads of that process drop their lines meanwhile. */
static pid_t describing_pid;
/* Wall-clock time this program was first seen, about its exec time. A fork without exec keeps the parent's. */
static struct timespec process_start_time;
/* Bytes read from /proc, used only by the thread that writes process_description. A command line needs no more bytes than the JSON kept of it, since each byte gives at least one byte of JSON. */
static char proc_file_bytes[ARGV_JSON_MAX];

/* Hashed keys of the datagram destinations this process has logged, so a program that sends many datagrams writes one line per socket and destination. Zero marks an empty slot. */
static uint64_t sent_destination_keys[SENT_DESTINATION_SLOTS];

/* Line text built in a fixed buffer. An append that does not fit sets overflowed, and the line is then dropped, since a cut line would not parse. */
struct text_buffer {
  char *bytes;
  size_t capacity;
  size_t length;
  int overflowed;
};

/* One call to log as a connection line. */
struct connection_attempt {
  /* `connect_start`, `connect` or `sendto`. */
  const char *event;
  /* SOCK_STREAM, SOCK_DGRAM or another type, 0 when unknown. */
  int socket_type;
  const struct sockaddr *destination;
  int source_port;
  /* When connect() began, or NULL for lines without `ts_start`. */
  const struct timespec *call_start_time;
  /* 0 or -1 as the call returned. */
  int result;
  /* errno after the call, logged only when result is not 0. */
  int call_errno;
};

/* What append_ancestors reads of a parent from /proc/<pid>/stat. */
struct process_status {
  /* 0 when it cannot be read. */
  pid_t parent_pid;
  int has_start_time;
  /* Wall-clock time the kernel created the process, in the clock of `proc_start`. */
  struct timespec start_time;
};

/* What read_process_status needs to turn a start time in clock ticks after boot into wall-clock time. */
struct boot_clock {
  struct timespec boot_time;
  unsigned long long ticks_per_second;
};

/* A lookup line being built. */
struct lookup_line {
  struct text_buffer text;
  /* Where the address list starts in text, so a repeated address can be found in it. */
  size_t addresses_start;
  unsigned address_count;
};

/* ---- Text ---- */

static void append_bytes(struct text_buffer *text, const char *bytes, size_t count) {
  if (text->overflowed || count > text->capacity - text->length) {
    text->overflowed = 1;
    return;
  }
  memcpy(text->bytes + text->length, bytes, count);
  text->length += count;
}

static void append_string(struct text_buffer *text, const char *string) {
  append_bytes(text, string, strlen(string));
}

static void append_unsigned(struct text_buffer *text, unsigned long long value) {
  char digits[NUMBER_TEXT_MAX];
  size_t start = sizeof digits;
  do {
    digits[--start] = (char)('0' + value % 10);
    value /= 10;
  } while (value);
  append_bytes(text, digits + start, sizeof digits - start);
}

/* Append a number in decimal without printf, which is not async-signal-safe. */
static void append_signed(struct text_buffer *text, long long value) {
  if (value < 0) {
    append_bytes(text, "-", 1);
    append_unsigned(text, 0ULL - (unsigned long long)value);
    return;
  }
  append_unsigned(text, (unsigned long long)value);
}

/* Append a wall-clock time as seconds with six decimals, the unit of every time in the file. */
static void append_time(struct text_buffer *text, const struct timespec *time) {
  char microseconds[6];
  long remaining = time->tv_nsec / 1000;
  for (int digit = 5; digit >= 0; digit--) {
    microseconds[digit] = (char)('0' + remaining % 10);
    remaining /= 10;
  }
  append_signed(text, (long long)time->tv_sec);
  append_bytes(text, ".", 1);
  append_bytes(text, microseconds, sizeof microseconds);
}

/*
 * Append raw text as a quoted JSON string with at most max_json_length bytes
 * between the quotes. Bytes are escaped one at a time, so a cut may fall
 * inside a UTF-8 character, which the reader decodes with errors="replace".
 */
static void append_json_string(struct text_buffer *text, const char *raw, size_t raw_length, size_t max_json_length) {
  static const char hex_digits[] = "0123456789abcdef";
  size_t json_length = 0;
  append_bytes(text, "\"", 1);
  for (size_t index = 0; index < raw_length; index++) {
    unsigned char byte = (unsigned char)raw[index];
    char escaped[] = {'\\', (char)byte, '0', '0', hex_digits[byte >> 4], hex_digits[byte & 0xF]};
    size_t escaped_length = byte == '"' || byte == '\\' ? 2 : byte < 0x20 || byte == 0x7F ? sizeof escaped : 0;
    if (escaped_length == sizeof escaped) escaped[1] = 'u';
    size_t piece_length = escaped_length ? escaped_length : 1;
    if (json_length + piece_length > max_json_length) break;
    append_bytes(text, escaped_length ? escaped : raw + index, piece_length);
    json_length += piece_length;
  }
  append_bytes(text, "\"", 1);
}

/* ---- Process description ---- */

/* Read the file /proc/<pid>/<file_name> into buffer and return the number of bytes read, or -1. */
static ssize_t read_proc_file(pid_t pid, const char *file_name, char *buffer, size_t capacity) {
  char path_bytes[sizeof "/proc//" + NUMBER_TEXT_MAX + sizeof "cmdline"];
  struct text_buffer path = {path_bytes, sizeof path_bytes, 0, 0};
  append_string(&path, "/proc/");
  append_signed(&path, pid);
  append_string(&path, "/");
  append_string(&path, file_name);
  append_bytes(&path, "", 1);
  if (path.overflowed) return -1;
  int fd = open(path_bytes, O_RDONLY | O_CLOEXEC);
  if (fd < 0) return -1;
  ssize_t length = read(fd, buffer, capacity);
  close(fd);
  return length;
}

/* Append the command line of process pid as one JSON string, its arguments joined by spaces. */
static void append_command_line(struct text_buffer *text, pid_t pid, size_t max_json_length) {
  ssize_t length = read_proc_file(pid, "cmdline", proc_file_bytes, max_json_length);
  if (length < 0) length = 0;
  while (length > 0 && proc_file_bytes[length - 1] == 0) length--;
  for (ssize_t index = 0; index < length; index++)
    if (proc_file_bytes[index] == 0) proc_file_bytes[index] = ' ';
  append_json_string(text, proc_file_bytes, (size_t)length, max_json_length);
}

/* Read the decimal number at the start of field into value and return whether it has a digit. */
static int read_unsigned(const char *field, const char *end, unsigned long long *value) {
  const char *digit = field;
  *value = 0;
  for (; digit < end && *digit >= '0' && *digit <= '9'; digit++) *value = *value * 10 + (unsigned long long)(*digit - '0');
  return digit > field;
}

/* Give the wall-clock time `ticks` clock ticks after boot, the unit of the start time in /proc/<pid>/stat. */
static struct timespec time_after_boot_of(const struct boot_clock *boot_clock, unsigned long long ticks) {
  unsigned long long ticks_per_second = boot_clock->ticks_per_second;
  long long nanoseconds = boot_clock->boot_time.tv_nsec + (long long)(ticks % ticks_per_second * NANOSECONDS_PER_SECOND / ticks_per_second);
  struct timespec time = {
      .tv_sec = boot_clock->boot_time.tv_sec + (time_t)(ticks / ticks_per_second) + (time_t)(nanoseconds / NANOSECONDS_PER_SECOND),
      .tv_nsec = (long)(nanoseconds % NANOSECONDS_PER_SECOND),
  };
  return time;
}

/*
 * Read the parent pid and the start time of process pid from
 * /proc/<pid>/stat into status, which the caller zeroes. The parent pid stays
 * 0 when it cannot be read, and has_start_time stays 0 when the start time
 * cannot be read or boot_clock is NULL.
 */
static void read_process_status(pid_t pid, const struct boot_clock *boot_clock, struct process_status *status) {
  ssize_t length = read_proc_file(pid, "stat", proc_file_bytes, sizeof proc_file_bytes);
  if (length <= 0) return;
  /* The command name in parentheses may hold spaces and parentheses, so the fields after it start at the last ')'. They are field 3, the state, and on, separated by single spaces. */
  const char *end = proc_file_bytes + length;
  const char *field = memrchr(proc_file_bytes, ')', (size_t)length);
  if (!field || end - field < 2) return;
  field += 2;
  unsigned long long value;
  for (int field_number = 3; field_number <= STAT_START_TIME_FIELD; field_number++) {
    if (field_number == STAT_PARENT_PID_FIELD && read_unsigned(field, end, &value)) status->parent_pid = (pid_t)value;
    if (field_number == STAT_START_TIME_FIELD && boot_clock && read_unsigned(field, end, &value)) {
      status->start_time = time_after_boot_of(boot_clock, value);
      status->has_start_time = 1;
    }
    field = memchr(field, ' ', (size_t)(end - field));
    if (!field) return;
    field++;
  }
}

/*
 * Find the clock tick rate and the wall-clock time of boot, the current
 * wall-clock time less the time since boot, and return whether both clocks
 * and the rate could be read. A boot time before 1970, e.g. from a wall clock
 * that was never set, counts as unreadable, since its part of a second would
 * be negative and append_time would write text that does not parse.
 */
static int read_boot_clock(struct boot_clock *boot_clock) {
  long ticks_per_second = sysconf(_SC_CLK_TCK);
  struct timespec wall_clock_now, since_boot;
  if (ticks_per_second <= 0 || clock_gettime(CLOCK_REALTIME, &wall_clock_now) != 0 || clock_gettime(CLOCK_BOOTTIME, &since_boot) != 0) return 0;
  long long nanoseconds = (long long)(wall_clock_now.tv_sec - since_boot.tv_sec) * NANOSECONDS_PER_SECOND + (wall_clock_now.tv_nsec - since_boot.tv_nsec);
  if (nanoseconds < 0) return 0;
  boot_clock->ticks_per_second = (unsigned long long)ticks_per_second;
  boot_clock->boot_time.tv_sec = (time_t)(nanoseconds / NANOSECONDS_PER_SECOND);
  boot_clock->boot_time.tv_nsec = (long)(nanoseconds % NANOSECONDS_PER_SECOND);
  return 1;
}

/*
 * Append the parent chain of the calling process, nearest first, up to init
 * or ANCESTORS_MAX parents. A parent's `proc_start` is when the kernel created
 * it, which for a program that a shell forked and then ran is within
 * milliseconds of its exec. It is left out when /proc does not give it.
 */
static void append_ancestors(struct text_buffer *text) {
  struct boot_clock boot_clock;
  int has_boot_clock = read_boot_clock(&boot_clock);
  pid_t ancestor_pid = getppid();
  for (int count = 0; count < ANCESTORS_MAX && ancestor_pid > 0; count++) {
    struct process_status status = {0};
    read_process_status(ancestor_pid, has_boot_clock ? &boot_clock : NULL, &status);
    append_string(text, count ? ",{\"pid\":" : "{\"pid\":");
    append_signed(text, ancestor_pid);
    if (status.has_start_time) {
      append_string(text, ",\"proc_start\":");
      append_time(text, &status.start_time);
    }
    append_string(text, ",\"argv\":");
    append_command_line(text, ancestor_pid, ANCESTOR_ARGV_JSON_MAX);
    append_string(text, "}");
    if (ancestor_pid == 1) break;
    ancestor_pid = status.parent_pid;
  }
}

/* Write the process fields of the calling process into process_description. */
static void write_process_description(pid_t pid) {
  struct text_buffer text = {process_description, sizeof process_description, 0, 0};
  if (process_start_time.tv_sec == 0) clock_gettime(CLOCK_REALTIME, &process_start_time);
  append_string(&text, "\"proc_start\":");
  append_time(&text, &process_start_time);
  append_string(&text, ",\"exe\":");
  ssize_t exe_length = readlink("/proc/self/exe", proc_file_bytes, EXE_JSON_MAX);
  append_json_string(&text, proc_file_bytes, exe_length > 0 ? (size_t)exe_length : 0, EXE_JSON_MAX);
  append_string(&text, ",\"argv\":");
  append_command_line(&text, pid, ARGV_JSON_MAX);
  append_string(&text, ",\"anc\":[");
  append_ancestors(&text);
  append_string(&text, "]}\n");
  process_description_length = text.overflowed ? 0 : text.length;
}

/* Make process_description describe the calling process and return whether it does. A thread that finds another thread of its process describing it gets 0. */
static int describe_process(pid_t pid) {
  pid_t claimed_pid = __atomic_load_n(&describing_pid, __ATOMIC_ACQUIRE);
  if (claimed_pid == pid) return 0;
  if (!__atomic_compare_exchange_n(&describing_pid, &claimed_pid, pid, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return 0;
  write_process_description(pid);
  __atomic_store_n(&described_pid, pid, __ATOMIC_RELEASE);
  return 1;
}

/* ---- Writing a line ---- */

/* Start a line with the fields every event has, the time it is written, the pid, the session id and the event name. */
static void begin_line(struct text_buffer *line, const char *event) {
  struct timespec now;
  clock_gettime(CLOCK_REALTIME, &now);
  append_string(line, "{\"ts\":");
  append_time(line, &now);
  append_string(line, ",\"pid\":");
  append_signed(line, getpid());
  append_string(line, ",\"sid\":");
  append_signed(line, getsid(0));
  append_string(line, ",\"ev\":\"");
  append_string(line, event);
  append_string(line, "\"");
}

/* Whether the file of fd can take length more bytes. A write past the file size limit of the program would kill it with SIGXFSZ. */
static int may_append(int fd, size_t length) {
  struct rlimit file_size_limit;
  if (getrlimit(RLIMIT_FSIZE, &file_size_limit) != 0) return 0;
  if (file_size_limit.rlim_cur == RLIM_INFINITY) return 1;
  struct stat file_status;
  return fstat(fd, &file_status) == 0 && (rlim_t)file_status.st_size + length <= file_size_limit.rlim_cur;
}

/*
 * Append the event fields and the process fields to CONNLOG_FILE as one line
 * in one write, so lines of concurrent programs do not mix. The file is opened
 * without O_CREAT, so a deleted file is not made again with the umask of
 * whichever program writes first, with O_NOFOLLOW, since its folder is
 * writable by everyone, and with O_NONBLOCK, so a FIFO put in its place cannot
 * block the program. Cancellation is off meanwhile, since open() and writev()
 * are cancellation points and a cancelled thread would leave a half-made
 * description or act on a cancel after its connect() had already succeeded.
 */
static void write_line(struct text_buffer *line) {
  append_string(line, ",");
  pid_t pid = getpid();
  if (line->overflowed) return;
  int cancel_state;
  pthread_setcancelstate(PTHREAD_CANCEL_DISABLE, &cancel_state);
  int is_described = __atomic_load_n(&described_pid, __ATOMIC_ACQUIRE) == pid || describe_process(pid);
  int fd = is_described && process_description_length > 0
               ? open(CONNLOG_FILE, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW | O_NOCTTY | O_NONBLOCK)
               : -1;
  if (fd >= 0) {
    struct iovec parts[] = {
        {line->bytes, line->length},
        {process_description, process_description_length},
    };
    if (may_append(fd, line->length + process_description_length)) {
      ssize_t written = writev(fd, parts, 2);
      (void)written;
    }
    close(fd);
  }
  pthread_setcancelstate(cancel_state, NULL);
}

/* ---- Socket addresses ---- */

/* Whether address is an IPv4 or IPv6 socket address long enough for its address and port to be read. */
static int is_inet_address(const struct sockaddr *address, socklen_t length) {
  if (!address || length < sizeof(sa_family_t)) return 0;
  if (address->sa_family == AF_INET) return length >= sizeof(struct sockaddr_in);
  /* The kernel accepts IPv6 addresses without the scope id field. */
  if (address->sa_family == AF_INET6) return length >= offsetof(struct sockaddr_in6, sin6_scope_id);
  return 0;
}

static const unsigned char *raw_address_of(const struct sockaddr *address) {
  if (address->sa_family == AF_INET) return (const unsigned char *)&((const struct sockaddr_in *)address)->sin_addr;
  return (const unsigned char *)&((const struct sockaddr_in6 *)address)->sin6_addr;
}

static int port_of(const struct sockaddr *address) {
  if (address->sa_family == AF_INET) return ntohs(((const struct sockaddr_in *)address)->sin_port);
  return ntohs(((const struct sockaddr_in6 *)address)->sin6_port);
}

static void append_ipv4_address(struct text_buffer *text, const unsigned char *raw_address) {
  for (int byte_index = 0; byte_index < 4; byte_index++) {
    if (byte_index > 0) append_bytes(text, ".", 1);
    append_unsigned(text, raw_address[byte_index]);
  }
}

/* Append an IPv6 address as eight hex groups without leading zeros, e.g. `2001:db8:0:0:0:0:0:1`. inet_ntop is not used, since it calls sprintf, which takes about 2 KB of stack and is not async-signal-safe. */
static void append_ipv6_address(struct text_buffer *text, const unsigned char *raw_address) {
  static const char hex_digits[] = "0123456789abcdef";
  for (int group = 0; group < 8; group++) {
    unsigned value = (unsigned)raw_address[2 * group] << 8 | raw_address[2 * group + 1];
    char digits[] = {':', hex_digits[value >> 12], hex_digits[(value >> 8) & 0xF], hex_digits[(value >> 4) & 0xF], hex_digits[value & 0xF]};
    size_t leading_zeros = value >= 0x1000 ? 0 : value >= 0x100 ? 1 : value >= 0x10 ? 2 : 3;
    if (group > 0) append_bytes(text, ":", 1);
    append_bytes(text, digits + 1 + leading_zeros, 4 - leading_zeros);
  }
}

/* Write the text of an IPv4 or IPv6 address and return whether it could. An IPv4 address mapped into IPv6 is written as IPv4, as the packet capture shows it. */
static int write_address_text(int family, const unsigned char *raw_address, char text_bytes[ADDRESS_TEXT_MAX]) {
  static const unsigned char mapped_ipv4_prefix[12] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xFF};
  struct text_buffer text = {text_bytes, ADDRESS_TEXT_MAX, 0, 0};
  if (family == AF_INET6 && memcmp(raw_address, mapped_ipv4_prefix, sizeof mapped_ipv4_prefix) == 0)
    append_ipv4_address(&text, raw_address + sizeof mapped_ipv4_prefix);
  else if (family == AF_INET6)
    append_ipv6_address(&text, raw_address);
  else if (family == AF_INET)
    append_ipv4_address(&text, raw_address);
  else
    return 0;
  append_bytes(&text, "", 1);
  return !text.overflowed;
}

/* Local port of socket fd, or 0 when it has none yet. */
static int source_port_of(int fd) {
  struct sockaddr_storage local_address;
  socklen_t length = sizeof local_address;
  if (getsockname(fd, (struct sockaddr *)&local_address, &length) != 0) return 0;
  if (!is_inet_address((struct sockaddr *)&local_address, length)) return 0;
  return port_of((struct sockaddr *)&local_address);
}

/* SOCK_STREAM, SOCK_DGRAM or another type of socket fd, or 0 when it cannot be read. */
static int socket_type_of(int fd) {
  int socket_type = 0;
  socklen_t length = sizeof socket_type;
  if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &socket_type, &length) != 0) return 0;
  return socket_type;
}

static const char *protocol_name_of(int socket_type) {
  if (socket_type == SOCK_STREAM) return "tcp";
  if (socket_type == SOCK_DGRAM) return "udp";
  return "other";
}

static int is_blocking(int fd) {
  int flags = fcntl(fd, F_GETFL);
  return flags >= 0 && !(flags & O_NONBLOCK);
}

static int is_numeric_address(const char *name) {
  struct in6_addr address;
  return inet_pton(AF_INET, name, &address) == 1 || inet_pton(AF_INET6, name, &address) == 1;
}

/* ---- Connection lines ---- */

static void record_connection(const struct connection_attempt *attempt) {
  char destination_text[ADDRESS_TEXT_MAX];
  if (!write_address_text(attempt->destination->sa_family, raw_address_of(attempt->destination), destination_text)) return;
  char line_bytes[CONNECTION_FIELDS_CAPACITY];
  struct text_buffer line = {line_bytes, sizeof line_bytes, 0, 0};
  begin_line(&line, attempt->event);
  append_string(&line, ",\"proto\":\"");
  append_string(&line, protocol_name_of(attempt->socket_type));
  append_string(&line, "\",\"dst_ip\":\"");
  append_string(&line, destination_text);
  append_string(&line, "\",\"dst_port\":");
  append_signed(&line, port_of(attempt->destination));
  append_string(&line, ",\"src_port\":");
  append_signed(&line, attempt->source_port);
  if (attempt->call_start_time) {
    append_string(&line, ",\"ts_start\":");
    append_time(&line, attempt->call_start_time);
  }
  append_string(&line, ",\"rc\":");
  append_signed(&line, attempt->result);
  append_string(&line, ",\"errno\":");
  append_signed(&line, attempt->result ? attempt->call_errno : 0);
  write_line(&line);
}

static uint64_t fnv_hash_of(uint64_t hash, const void *bytes, size_t length) {
  for (size_t index = 0; index < length; index++) hash = (hash ^ ((const unsigned char *)bytes)[index]) * FNV_PRIME;
  return hash;
}

/* A key of the process, socket and destination of a datagram. Never 0, which marks an empty slot. */
static uint64_t sent_destination_key_of(int fd, int source_port, const struct sockaddr *destination) {
  struct {
    pid_t pid;
    int fd;
    int source_port;
    int destination_port;
    int family;
    unsigned char destination_address[sizeof(struct in6_addr)];
  } identity;
  memset(&identity, 0, sizeof identity);
  identity.pid = getpid();
  identity.fd = fd;
  identity.source_port = source_port;
  identity.destination_port = port_of(destination);
  identity.family = destination->sa_family;
  memcpy(identity.destination_address, raw_address_of(destination), destination->sa_family == AF_INET ? sizeof(struct in_addr) : sizeof(struct in6_addr));
  return fnv_hash_of(FNV_OFFSET_BASIS, &identity, sizeof identity) | 1;
}

/*
 * Whether this is the first datagram this process sends from socket fd and
 * this local port to destination. The local port tells a reused descriptor
 * from the socket that had it before.
 */
static int is_first_datagram(int fd, int source_port, const struct sockaddr *destination) {
  uint64_t key = sent_destination_key_of(fd, source_port, destination);
  /* The low bit of a key is always 1, so the slot comes from higher bits. */
  uint64_t *slot = &sent_destination_keys[(key >> 8) % SENT_DESTINATION_SLOTS];
  if (__atomic_load_n(slot, __ATOMIC_RELAXED) == key) return 0;
  __atomic_store_n(slot, key, __ATOMIC_RELAXED);
  return 1;
}

/* ---- Lookup lines ---- */

static void begin_lookup_line(struct lookup_line *lookup, const char *api, const char *name, int result) {
  begin_line(&lookup->text, "resolve");
  append_string(&lookup->text, ",\"api\":\"");
  append_string(&lookup->text, api);
  append_string(&lookup->text, "\",\"name\":");
  append_json_string(&lookup->text, name, strnlen(name, DNS_NAME_MAX_LENGTH), DNS_NAME_MAX_LENGTH);
  append_string(&lookup->text, ",\"rc\":");
  append_signed(&lookup->text, result);
  append_string(&lookup->text, ",\"addrs\":[");
  lookup->addresses_start = lookup->text.length;
  lookup->address_count = 0;
}

/* List an address the lookup gave once, up to ADDRESSES_PER_LOOKUP_MAX addresses. */
static void add_looked_up_address(struct lookup_line *lookup, int family, const unsigned char *raw_address) {
  char address_text[ADDRESS_TEXT_MAX];
  if (lookup->address_count >= ADDRESSES_PER_LOOKUP_MAX || !write_address_text(family, raw_address, address_text)) return;
  /* The quotes make the search match whole entries, so 1.2.3.4 is not found in 11.2.3.4. */
  char quoted_address[ADDRESS_TEXT_MAX + 2];
  struct text_buffer quoted = {quoted_address, sizeof quoted_address, 0, 0};
  append_string(&quoted, "\"");
  append_string(&quoted, address_text);
  append_string(&quoted, "\"");
  struct text_buffer *text = &lookup->text;
  if (memmem(text->bytes + lookup->addresses_start, text->length - lookup->addresses_start, quoted_address, quoted.length)) return;
  if (lookup->address_count > 0) append_bytes(text, ",", 1);
  append_bytes(text, quoted_address, quoted.length);
  lookup->address_count++;
}

static void finish_lookup_line(struct lookup_line *lookup) {
  append_string(&lookup->text, "]");
  write_line(&lookup->text);
}

/* End a getaddrinfo() call and log it, unless its name was an address already. */
static void end_address_info_lookup(const char *name, int result, const struct addrinfo *address_list) {
  inside_name_lookup = 0;
  int call_errno = errno;
  if (name && !is_numeric_address(name)) {
    char line_bytes[LOOKUP_FIELDS_CAPACITY];
    struct lookup_line lookup = {.text = {line_bytes, sizeof line_bytes, 0, 0}};
    begin_lookup_line(&lookup, "getaddrinfo", name, result);
    for (const struct addrinfo *entry = address_list; entry; entry = entry->ai_next)
      if (is_inet_address(entry->ai_addr, entry->ai_addrlen))
        add_looked_up_address(&lookup, entry->ai_addr->sa_family, raw_address_of(entry->ai_addr));
    finish_lookup_line(&lookup);
  }
  errno = call_errno;
}

/* End a gethostbyname() call of the kind api and log it. */
static void end_host_entry_lookup(const char *api, const char *name, const struct hostent *host_entry) {
  inside_name_lookup = 0;
  int call_errno = errno;
  if (name) {
    char line_bytes[LOOKUP_FIELDS_CAPACITY];
    struct lookup_line lookup = {.text = {line_bytes, sizeof line_bytes, 0, 0}};
    begin_lookup_line(&lookup, api, name, host_entry ? 0 : -1);
    int is_inet = host_entry && (host_entry->h_addrtype == AF_INET || host_entry->h_addrtype == AF_INET6);
    if (is_inet && host_entry->h_addr_list)
      for (char **address = host_entry->h_addr_list; *address; address++)
        add_looked_up_address(&lookup, host_entry->h_addrtype, (const unsigned char *)*address);
    finish_lookup_line(&lookup);
  }
  errno = call_errno;
}

/* The result of a gethostbyname() whose libc function was not found. */
static struct hostent *missing_host_entry(void) {
  h_errno = NO_RECOVERY;
  return NULL;
}

/* ---- Start ---- */

/* Find the libc functions the wrappers call, once. A wrapper called before the constructor, e.g. from the constructor of another library, finds them itself. */
static void find_real_functions_once(void) {
  if (__atomic_load_n(&real_functions_found, __ATOMIC_ACQUIRE)) return;
  int saved_errno = errno;
  real_functions.connect = (connect_function *)dlsym(RTLD_NEXT, "connect");
  real_functions.sendto = (sendto_function *)dlsym(RTLD_NEXT, "sendto");
  real_functions.getaddrinfo = (getaddrinfo_function *)dlsym(RTLD_NEXT, "getaddrinfo");
  real_functions.gethostbyname = (gethostbyname_function *)dlsym(RTLD_NEXT, "gethostbyname");
  real_functions.gethostbyname2 = (gethostbyname2_function *)dlsym(RTLD_NEXT, "gethostbyname2");
  real_functions.gethostbyname_r = (gethostbyname_r_function *)dlsym(RTLD_NEXT, "gethostbyname_r");
  __atomic_store_n(&real_functions_found, 1, __ATOMIC_RELEASE);
  errno = saved_errno;
}

__attribute__((constructor)) static void start_connlog(void) {
  int saved_errno = errno;
  find_real_functions_once();
  describe_process(getpid());
  errno = saved_errno;
}

/* ---- Wrapped functions ---- */

int connect(int fd, const struct sockaddr *address, socklen_t address_length) {
  int entry_errno = errno;
  find_real_functions_once();
  if (!real_functions.connect) {
    errno = ENOSYS;
    return -1;
  }
  int is_logged = !inside_name_lookup && is_inet_address(address, address_length);
  struct timespec call_start_time;
  int socket_type = 0;
  if (is_logged) {
    clock_gettime(CLOCK_REALTIME, &call_start_time);
    socket_type = socket_type_of(fd);
    /* A blocking connect to a host that never answers can be killed before it returns, so the attempt is also noted before the call. */
    if (socket_type == SOCK_STREAM && is_blocking(fd)) {
      struct connection_attempt attempt = {
          .event = "connect_start", .socket_type = socket_type, .destination = address, .source_port = source_port_of(fd)};
      record_connection(&attempt);
    }
    errno = entry_errno;
  }
  int result = real_functions.connect(fd, address, address_length);
  int call_errno = errno;
  if (is_logged) {
    struct connection_attempt attempt = {
        .event = "connect",
        .socket_type = socket_type,
        .destination = address,
        .source_port = source_port_of(fd),
        .call_start_time = &call_start_time,
        .result = result,
        .call_errno = call_errno,
    };
    record_connection(&attempt);
  }
  errno = call_errno;
  return result;
}

ssize_t sendto(int fd, const void *data, size_t data_length, int flags, const struct sockaddr *destination, socklen_t destination_length) {
  find_real_functions_once();
  if (!real_functions.sendto) {
    errno = ENOSYS;
    return -1;
  }
  ssize_t result = real_functions.sendto(fd, data, data_length, flags, destination, destination_length);
  int call_errno = errno;
  /* Only a call that succeeded shows that the destination pointer can be read. */
  if (result >= 0 && !inside_name_lookup && is_inet_address(destination, destination_length)) {
    int source_port = source_port_of(fd);
    if (is_first_datagram(fd, source_port, destination)) {
      struct connection_attempt attempt = {
          .event = "sendto",
          .socket_type = socket_type_of(fd),
          .destination = destination,
          .source_port = source_port,
      };
      record_connection(&attempt);
    }
  }
  errno = call_errno;
  return result;
}

/*
 * The four lookup wrappers share their start and end through helpers. The call
 * in between differs in type, and only a macro could merge it, which would
 * hide the return from the reader.
 */
int getaddrinfo(const char *node, const char *service, const struct addrinfo *hints, struct addrinfo **address_list) {
  find_real_functions_once();
  if (!real_functions.getaddrinfo) {
    errno = ENOSYS;
    return EAI_SYSTEM;
  }
  inside_name_lookup = 1;
  int result = real_functions.getaddrinfo(node, service, hints, address_list);
  end_address_info_lookup(node, result, result == 0 && address_list ? *address_list : NULL);
  return result;
}

struct hostent *gethostbyname(const char *name) {
  find_real_functions_once();
  if (!real_functions.gethostbyname) return missing_host_entry();
  inside_name_lookup = 1;
  struct hostent *host_entry = real_functions.gethostbyname(name);
  end_host_entry_lookup("gethostbyname", name, host_entry);
  return host_entry;
}

struct hostent *gethostbyname2(const char *name, int family) {
  find_real_functions_once();
  if (!real_functions.gethostbyname2) return missing_host_entry();
  inside_name_lookup = 1;
  struct hostent *host_entry = real_functions.gethostbyname2(name, family);
  end_host_entry_lookup("gethostbyname2", name, host_entry);
  return host_entry;
}

int gethostbyname_r(const char *name, struct hostent *result_entry, char *buffer, size_t buffer_length, struct hostent **host_entry, int *host_errno) {
  find_real_functions_once();
  if (!real_functions.gethostbyname_r) {
    if (host_entry) *host_entry = NULL;
    if (host_errno) *host_errno = NO_RECOVERY;
    return ENOSYS;
  }
  inside_name_lookup = 1;
  int result = real_functions.gethostbyname_r(name, result_entry, buffer, buffer_length, host_entry, host_errno);
  end_host_entry_lookup("gethostbyname_r", name, result == 0 && host_entry ? *host_entry : NULL);
  return result;
}
