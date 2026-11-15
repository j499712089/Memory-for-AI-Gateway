# -*- coding: utf-8 -*-
"""Memory Gateway 守护进程：按顺序拉起网关、worker、同源代理，挂了自动重启，状态写到 run/status.json。

用法（一般由计划任务「MemoryGatewaySupervisor」在登录时用 pythonw 启动）：
    pythonw supervisor.py run            常驻守护（已有实例在跑就直接退出）
    python  supervisor.py status         打印当前状态
    python  supervisor.py stop           让守护进程停止全部服务并退出
    python  supervisor.py restart <名字>  重启单个服务：gateway / worker / proxy

控制方式是 run/ 下的标志文件（stop.flag、restart-<名字>.flag），看板的「重启」按钮也走这条路。
"""
import json
import msvcrt
import os
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(ROOT, "run")
LOGS = os.path.join(RUN, "logs")
STATUS = os.path.join(RUN, "status.json")
LOCK = os.path.join(RUN, "supervisor.lock")
VAULT = r"F:\memory_plus"
PYTHON = os.path.join(os.path.dirname(sys.executable), "python.exe")
# 代理必须固定用 C:\Python314（计划任务同款、装了 sentence_transformers/transformers/torch 的完整环境）。
# 不能用上面的 PYTHON：它跟随 supervisor 的 sys.executable，一旦 supervisor 被 PATH 里的 pythonw
# （例如 workbuddy 自带 3.13，无 transformers）手动拉起，代理就会缺依赖、向量模型报
# ModuleNotFoundError: No module named 'transformers' 而退回关键词检索。
PYTHON314 = r"C:\Python314\python.exe"

CHECK_EVERY = 5          # 秒：多久巡检一次
HEALTH_EVERY = 15        # 秒：多久做一次 HTTP 健康检查
HEALTH_FAILS = 3         # 连续几次健康检查失败视为卡死，强制重启
STABLE_AFTER = 300       # 秒：连续运行这么久后，重启退避清零
BACKOFF = [2, 5, 10, 30, 60]
LOG_MAX = 20 * 1024 * 1024

# ---- 每日 checkpoint 清理（防复发）----
# 流式 checkpoint 快照只会堆积不会自删（源码 internal/l0/l0.go 只写不删），曾经堆到 55 万
# 文件/184GB，把 gateway 启动恢复的 WalkDir 拖到永久卡死。这里每天触发一次清理脚本，
# 脚本按「turn_ledger.final_status 为终态(complete/partial/error/cancelled)才删」判据，
# 只删昨天及更早的快照（--days 1 保护当天正在写的），零误删。
CLEANUP_SCRIPT = os.path.join(ROOT, "tools", "cleanup_checkpoints.py")
CLEANUP_MARK = os.path.join(RUN, "checkpoint-cleanup.last")   # 记上次清理日期，防一天内重复触发
CLEANUP_HOUR = 3                                              # 每天 03:00 之后第一次巡检才触发

# ---- WAL checkpoint（防「database is locked」崩溃循环）----
# gateway.exe 被 taskkill /F 强杀时，SQLite WAL 没机会收尾 checkpoint，越积越大（实测 592MB），
# 导致重启恢复超时 + 反复 database is locked。这里在网关重启前把 WAL 刷回主库并截断，
# 并监测 WAL 大小，超过阈值就主动触发一次「checkpoint 重启」，把崩溃循环掐断在源头。
GATEWAY_DB = os.path.join(VAULT, ".runtime", "memory-gateway.db")
WAL_RESTART_THRESHOLD = 200 * 1024 * 1024   # WAL 超过 200MB 主动重启网关触发 checkpoint
WAL_CHECK_EVERY = 60                        # 秒：多久查一次 WAL 大小
WAL_RESTART_COOLDOWN = 600                  # 秒：两次 WAL 触发重启至少间隔 10 分钟（防重启循环）
_last_wal_check = 0.0
_last_wal_restart = 0.0

NO_WINDOW = 0x08000000 | 0x00000200   # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

SERVICES = [
    {"name": "gateway", "label": "网关", "cmd": [os.path.join(VAULT, "gateway.exe")], "cwd": VAULT,
     "port": 8096, "health": "http://127.0.0.1:8096/api/health", "image": "gateway.exe"},
    # 2026-11-03 停用：worker.exe 源码已彻底丢失（磁盘/git 历史/回收站/.trash 均查无 cmd/worker/main.go），
    # 且 gateway/.env 里 AUTO_L0_TO_L1=false（自动提炼本就关闭），唯一仍在跑的 git 定时提交也自 10-16 停摆。
    # 停用以消除「缺少程序文件」误报；日后找回源码再取消注释恢复。
    # {"name": "worker", "label": "提炼 worker", "cmd": [os.path.join(VAULT, "worker.exe")], "cwd": VAULT,
    #  "port": None, "health": None, "image": "worker.exe"},
    {"name": "proxy", "label": "看板代理", "cmd": [PYTHON314, "-u", os.path.join(ROOT, "proxy", "gateway-proxy.py")],
     "cwd": os.path.join(ROOT, "proxy"), "port": 8200, "health": "http://127.0.0.1:8200/api/system/ping", "image": None},
]


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg):
    line = "%s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    with open(os.path.join(LOGS, "supervisor.log"), "a", encoding="utf-8") as f:
        f.write(line)


def rotate(path):
    """日志超过 20MB 就挪成 .1（只留一份旧的），避免越积越大。"""
    try:
        if os.path.getsize(path) > LOG_MAX:
            os.replace(path, path + ".1")
    except OSError:
        pass


class LogPump(threading.Thread):
    """子进程输出经管道由守护进程写盘：文件不被子进程占着，运行中也能按大小轮转。"""

    def __init__(self, path, header):
        super().__init__(daemon=True)
        self.path = path
        self.stream = None
        rotate(path)
        self.f = open(path, "ab")
        self.n = self.f.tell()
        self.write(header.encode("utf-8"))

    def write(self, data):
        self.f.write(data)
        self.f.flush()
        self.n += len(data)
        if self.n > LOG_MAX:
            self.f.close()
            rotate(self.path)
            self.f = open(self.path, "ab")
            self.n = 0

    def attach(self, stream):
        self.stream = stream
        self.start()

    def run(self):
        for line in iter(self.stream.readline, b""):
            try:
                self.write(line)
            except OSError:
                pass
        self.f.close()

    def abandon(self):
        """子进程没起来：没有管道可读，直接关文件。"""
        self.f.close()


def pids_on_port(port):
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                         encoding="mbcs", errors="ignore", creationflags=0x08000000).stdout
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(":%d" % port) and parts[3] == "LISTENING":
            pids.add(int(parts[4]))
    return pids


def kill_pid(pid, tree=True):
    """tree=False 只结束这一个进程：清理占端口的旧实例时必须这样——本守护进程可能就是它拉起来的
    （看板代理的互保），按进程树杀会把自己一起带走。"""
    args = ["taskkill", "/F"] + (["/T"] if tree else []) + ["/PID", str(pid)]
    subprocess.run(args, capture_output=True, creationflags=0x08000000)


def http_ok(url, timeout=4):
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 400, int((time.perf_counter() - t) * 1000)
    except Exception:
        return False, None


def checkpoint_gateway_wal():
    """在网关进程完全退出后，用独立连接把堆积的 WAL 刷回主库并截断。

    只在 WAL > 1MB 时才动；TRUNCATE 需要独占写锁，所以必须在网关被杀干净、没有别的
    连接占用之后调用（stop() 里 kill+wait 之后）。失败只记日志不阻断重启——最坏情况
    就是下次重启继续带着大 WAL，不会比现状更糟。
    """
    import sqlite3
    wal = GATEWAY_DB + "-wal"
    try:
        before = os.path.getsize(wal)
    except OSError:
        return
    if before < 1 * 1024 * 1024:
        return
    t0 = time.time()
    try:
        con = sqlite3.connect(GATEWAY_DB, timeout=30)
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
    except Exception as e:
        log("WAL checkpoint 失败：%r" % e)
        return
    try:
        after = os.path.getsize(wal)
    except OSError:
        after = -1
    log("WAL checkpoint 完成：%.0f MB -> %.0f MB，耗时 %.1fs"
        % (before / 1048576, after / 1048576, time.time() - t0))


def maybe_wal_restart(services):
    """WAL 超过阈值时主动重启网关（stop 里会顺带 checkpoint），防患于未然。"""
    global _last_wal_check, _last_wal_restart
    t = time.time()
    if t - _last_wal_check < WAL_CHECK_EVERY:
        return
    _last_wal_check = t
    try:
        size = os.path.getsize(GATEWAY_DB + "-wal")
    except OSError:
        return
    if size <= WAL_RESTART_THRESHOLD or t - _last_wal_restart < WAL_RESTART_COOLDOWN:
        return
    for s in services:
        if s.name == "gateway" and s.proc is not None and s.proc.poll() is None:
            _last_wal_restart = t
            log("WAL 达 %.0f MB，超过阈值 %.0f MB，主动重启网关触发 checkpoint"
                % (size / 1048576, WAL_RESTART_THRESHOLD / 1048576))
            s.restart("WAL 过大，主动 checkpoint")
            s.streak = 0
            s.next_start = time.time() + 1
            break


class Service:
    def __init__(self, spec):
        self.spec = spec
        self.proc = None
        self.log = None
        self.started = None
        self.restarts = 0
        self.streak = 0           # 连续非正常退出次数，决定退避时间
        self.next_start = 0.0
        self.fails = 0
        self.last_health = 0.0
        self.health_ms = None
        self.last_exit = None
        self.last_restart_at = None
        self.state = "stopped"

    @property
    def name(self):
        return self.spec["name"]

    def clear_squatters(self):
        """端口或进程名被别的实例占着（手动启动的、上一个守护留下的），先清掉，避免起两份。"""
        if self.spec["port"]:
            for pid in pids_on_port(self.spec["port"]):
                if pid == os.getpid():
                    continue
                log("[%s] 端口 %d 被 PID %d 占用，结束它" % (self.name, self.spec["port"], pid))
                kill_pid(pid, tree=False)
                for _ in range(10):          # 等端口真正释放，免得新进程绑定失败
                    if pid not in pids_on_port(self.spec["port"]):
                        break
                    time.sleep(.3)
        if self.spec["image"]:
            # 只杀端口占用的旧实例不够：网关可能卡在「启动恢复」阶段、从没绑定过端口，
            # 按端口永远找不到它，僵尸会越积越多、互相抢数据库锁。所以有 image 的一律按映像名清一遍。
            subprocess.run(["taskkill", "/F", "/IM", self.spec["image"]], capture_output=True, creationflags=0x08000000)

    def start(self):
        # 程序文件不在（例如 worker.exe 被删/没装）：不当作崩溃重试，标成 missing 每 10 分钟再看一眼。
        exe = self.spec["cmd"][0]
        if os.path.isabs(exe) and not os.path.exists(exe):
            if self.state != "missing":
                log("[%s] 缺少程序文件 %s，先标记为 missing" % (self.name, exe))
            self.state = "missing"
            self.last_exit = "缺少程序文件：%s" % exe
            self.proc = None
            self.next_start = time.time() + 600
            return
        self.clear_squatters()
        # 网关重启前，把上一次强杀留下的 WAL 刷回主库（此时旧进程已被 clear_squatters 清掉、写锁已释放）
        if self.name == "gateway":
            time.sleep(1)
            checkpoint_gateway_wal()
        self.log = LogPump(os.path.join(LOGS, self.name + ".log"),
                           "\n===== %s 启动 =====\n" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("HF_HOME", r"D:\video-wf\cache\huggingface")
        try:
            self.proc = subprocess.Popen(self.spec["cmd"], cwd=self.spec["cwd"], stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         env=env, creationflags=NO_WINDOW)
        except OSError as e:
            self.last_exit = "无法启动：%s" % e
            log("[%s] %s" % (self.name, self.last_exit))
            self.log.abandon()
            self.log = None
            self.proc = None
            self.schedule_retry()
            return
        self.log.attach(self.proc.stdout)
        self.started = time.time()
        self.fails = 0
        self.last_health = time.time()   # 给冷启动留一个检查周期
        self.state = "starting" if self.spec["health"] else "up"
        log("[%s] 已启动 PID %d" % (self.name, self.proc.pid))

    def stop(self, why):
        if self.proc and self.proc.poll() is None:
            log("[%s] 停止（%s）" % (self.name, why))
            kill_pid(self.proc.pid)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
        # 网关被 taskkill /F 强杀后 WAL 不会自动收尾，趁进程已死、写锁已释放，把 WAL 刷回主库
        if self.name == "gateway":
            time.sleep(1)        # 等 OS 完全释放 SQLite 文件句柄
            checkpoint_gateway_wal()
        self.proc = None
        self.log = None          # 日志文件由 LogPump 读到管道结束后自己关
        self.state = "stopped"

    def schedule_retry(self):
        delay = BACKOFF[min(self.streak, len(BACKOFF) - 1)]
        self.streak += 1
        self.next_start = time.time() + delay
        self.state = "restarting"

    def restart(self, why):
        self.stop(why)
        self.restarts += 1
        self.last_restart_at = now_iso()
        self.schedule_retry()

    def tick(self):
        t = time.time()
        if self.proc is None:
            if self.state != "stopped" and t >= self.next_start:
                self.start()
            return
        code = self.proc.poll()
        if code is not None:
            self.last_exit = "退出码 %s · %s" % (code, datetime.now().strftime("%m-%d %H:%M:%S"))
            log("[%s] 进程意外退出（%s），准备重启" % (self.name, self.last_exit))
            self.proc = None
            self.log = None
            self.restarts += 1
            self.last_restart_at = now_iso()
            self.schedule_retry()
            return
        if self.started and t - self.started > STABLE_AFTER:
            self.streak = 0
        if self.spec["health"] and t - self.last_health >= HEALTH_EVERY:
            self.last_health = t
            ok, ms = http_ok(self.spec["health"])
            self.health_ms = ms
            if ok:
                self.fails = 0
                self.state = "up"
            else:
                self.fails += 1
                # 启动窗口内只算「启动中」：gateway 加载大数据库(数百MB)+启动恢复(integrity/outbox 重放)可能要好几分钟，给足 600 秒
                if t - self.started < 600:
                    self.state = "starting"
                elif self.fails >= HEALTH_FAILS:
                    self.last_exit = "健康检查连续 %d 次失败（卡死）" % self.fails
                    self.restart(self.last_exit)
                else:
                    self.state = "degraded"

    def snapshot(self):
        alive = self.proc is not None and self.proc.poll() is None
        return {"name": self.name, "label": self.spec["label"], "state": self.state,
                "pid": self.proc.pid if alive else None, "port": self.spec["port"],
                "uptime_s": int(time.time() - self.started) if alive and self.started else 0,
                "restarts": self.restarts, "last_exit": self.last_exit, "last_restart_at": self.last_restart_at,
                "health_ms": self.health_ms, "health_fails": self.fails,
                "next_retry_in": max(0, int(self.next_start - time.time())) if self.state == "restarting" else None}


def write_status(services, started, state="running"):
    data = {"supervisor": {"pid": os.getpid(), "state": state, "started_at": started, "updated_at": now_iso(),
                           "check_every": CHECK_EVERY},
            "services": [s.snapshot() for s in services]}
    tmp = STATUS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATUS)


def flag(name):
    return os.path.join(RUN, name)


def maybe_cleanup_checkpoints():
    """每天触发一次 checkpoint 清理（防复发），非阻塞。

    条件触发：只有日期翻篇、且已过 CLEANUP_HOUR 点才触发；脚本内部还会按 final_status
    终态再过滤一遍（零误删）。清理用子进程异步跑，不阻塞守护巡检，也不抢 gateway 写锁
    （脚本用只读 mode=ro 连库）。
    """
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        last = open(CLEANUP_MARK, encoding="utf-8").read().strip() if os.path.exists(CLEANUP_MARK) else ""
    except OSError:
        last = ""
    if last == today or datetime.now().hour < CLEANUP_HOUR:
        return
    if not os.path.exists(CLEANUP_SCRIPT):
        log("checkpoint 清理脚本缺失：%s" % CLEANUP_SCRIPT)
        return
    # 先写标记再触发，避免清理期间（可能几分钟）重复触发；就算这次失败也明天再试
    try:
        with open(CLEANUP_MARK, "w", encoding="utf-8") as f:
            f.write(today)
    except OSError:
        pass
    log("触发每日 checkpoint 清理（防复发）")
    try:
        subprocess.Popen([PYTHON, CLEANUP_SCRIPT, "--days", "1", "--apply"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=NO_WINDOW)
    except OSError as e:
        log("checkpoint 清理启动失败：%r" % e)


def run():
    os.makedirs(LOGS, exist_ok=True)
    lock = open(LOCK, "a+")
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return 0          # 已有守护在跑：计划任务每 5 分钟的补位触发会走到这里，直接退出
    rotate(os.path.join(LOGS, "supervisor.log"))
    for f in os.listdir(RUN):
        if f.endswith(".flag"):
            os.remove(os.path.join(RUN, f))
    started = now_iso()
    log("守护进程启动 PID %d" % os.getpid())
    services = [Service(s) for s in SERVICES]
    for s in services:
        s.start()
        if s.spec["health"]:
            # 有健康检查的服务（网关）先等它真正 healthy 再拉下一个：代理直连同一个 SQLite 库，
            # 网关启动恢复（740MB 库 integrity_check + 本地缓冲重放）要 60 秒上下，若代理在恢复期
            # 抢先读写会抢写锁，把网关启动拖到数百秒甚至卡死。这里轮询健康检查，最多等 600 秒
            # （与 tick 的启动窗口一致），期间网关仍在推进；进程一旦退出立即跳出。
            deadline = time.time() + 600
            while time.time() < deadline:
                if s.proc is None or s.proc.poll() is not None:
                    break
                ok, _ = http_ok(s.spec["health"])
                if ok:
                    break
                time.sleep(2)
        elif s.spec["port"]:
            # 等端口起来再拉下一个：worker 和代理都依赖网关
            for _ in range(20):
                if s.proc is None or s.proc.poll() is not None or pids_on_port(s.spec["port"]):
                    break
                time.sleep(.5)
    while True:
        try:
            if step(services, started):
                return 0
            maybe_cleanup_checkpoints()
        except Exception as e:      # 单次巡检出错不能让守护本身退出
            log("巡检出错：%r" % e)
        time.sleep(CHECK_EVERY)


def step(services, started):
    """一次巡检；返回 True 表示收到停止指令、应当退出。"""
    maybe_wal_restart(services)
    if os.path.exists(flag("stop.flag")):
        os.remove(flag("stop.flag"))
        for s in reversed(services):
            s.stop("收到停止指令")
        write_status(services, started, "stopped")
        log("守护进程按指令退出")
        return True
    for s in services:
        rf = flag("restart-%s.flag" % s.name)
        if os.path.exists(rf):
            os.remove(rf)
            s.restart("手动重启")
            s.streak = 0
            s.next_start = time.time() + 1
        s.tick()
    write_status(services, started)
    return False


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "run":
        try:
            return run()
        except Exception as e:      # 守护自己崩了：记下来，非 0 退出让计划任务按策略重新拉起
            log("守护进程异常退出：%r" % e)
            return 1
    if cmd == "status":
        print(open(STATUS, encoding="utf-8").read() if os.path.exists(STATUS) else "还没有状态文件（守护没运行过）")
        return 0
    if cmd == "stop":
        open(flag("stop.flag"), "w").close()
        print("已发送停止指令，%d 秒内生效" % CHECK_EVERY)
        return 0
    if cmd == "restart" and len(argv) > 2 and argv[2] in [s["name"] for s in SERVICES]:
        open(flag("restart-%s.flag" % argv[2]), "w").close()
        print("已发送重启指令：%s" % argv[2])
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
