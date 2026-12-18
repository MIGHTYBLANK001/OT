
import fcntl, hashlib, json, os, platform, re, signal, socket, subprocess, tarfile, time, urllib.request
from pathlib import Path
from urllib.parse import urlencode
import streamlit as st

BASE, PORT = Path("/tmp/.agsb_stable"), 49999
BASE.mkdir(exist_ok=True)

st.set_page_config(page_title="EcoTracker", page_icon="🌿", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@400;600;700;800&display=swap');
:root{--bg:#F5F5EC;--green:#153D2E;--lime:#C8FF4D;--muted:#788579;--line:#DFE5D8;--card:#FFFEF8}
.stApp{background:var(--bg);color:var(--green);font-family:'DM Sans',sans-serif}
.block-container{max-width:1160px;padding:2rem 2rem 4rem}
h1,h2,h3,[data-testid=stMetricValue]{font-family:Manrope,sans-serif!important;color:var(--green)!important;letter-spacing:-.04em}
h1{font-size:clamp(2.5rem,5vw,4.4rem)!important;line-height:1.05!important}
[data-testid=stMetric]{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:1.2rem}
[data-testid=stMetricLabel]{color:var(--muted)!important}
.stButton>button,.stFormSubmitButton>button{background:var(--green);color:white;border:1px solid var(--green);border-radius:11px;font-weight:700;min-height:2.7rem}
.stButton>button:hover,.stFormSubmitButton>button:hover{background:var(--lime);color:var(--green);border-color:var(--lime)}
.stTextInput input,.stSelectbox [data-baseweb=select]>div{background:var(--card);border-color:var(--line);border-radius:10px}
[data-testid=stProgressBar]>div>div{background:var(--lime)}
[data-testid=stVerticalBlockBorderWrapper]{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:1rem}
.hero{background:var(--green);color:var(--bg);padding:clamp(1.7rem,4vw,3.5rem);border-radius:26px;margin:1rem 0 1.5rem;position:relative;overflow:hidden}
.hero:after{content:"";position:absolute;width:260px;height:260px;right:-70px;top:-100px;border:1px solid #C8FF4D66;border-radius:50%;box-shadow:0 0 0 28px #C8FF4D0A,0 0 0 60px #C8FF4D08}
.hero h1{color:var(--bg)!important;margin:.7rem 0}
.hero p{color:#D6E2D4;max-width:590px;line-height:1.7}
.eyebrow,.section{font-size:.75rem;font-weight:800;letter-spacing:.14em;text-transform:uppercase}
.eyebrow{color:var(--lime)}
.section{color:var(--muted);margin:.8rem 0}
.pill{display:inline-block;border:1px solid #C8FF4D66;color:var(--lime);background:#C8FF4D12;padding:.4rem .7rem;border-radius:99px;font-size:.75rem;font-weight:700}
.tip{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:1rem 1.1rem;margin-bottom:.7rem}
.tip b{font-family:Manrope,sans-serif}
.tip p{color:var(--muted);font-size:.88rem;margin:.35rem 0 0}
.impact{background:var(--lime);padding:1.3rem;border-radius:18px;margin-bottom:.8rem}
.impact h2{margin:.35rem 0}
.impact p{font-size:.88rem;margin:0}
.footer{color:var(--muted);font-size:.78rem;border-top:1px solid var(--line);padding-top:1rem;margin-top:2.5rem}
#MainMenu,footer{visibility:hidden}
@media(max-width:700px){.block-container{padding:1rem}.hero{border-radius:20px}}
</style>
""", unsafe_allow_html=True)


def fetch(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "EcoTracker"})
    with urllib.request.urlopen(req, timeout=45) as r:
        dest.write_bytes(r.read())


def binary(repo, pattern, name):
    path = BASE / name
    if path.exists() and os.access(path, os.X_OK):
        return path
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest", headers={"User-Agent": "EcoTracker"})
    with urllib.request.urlopen(req, timeout=20) as r:
        release = json.load(r)
    asset = next((a for a in release["assets"] if re.search(pattern, a["name"], re.I)), None)
    if not asset:
        raise RuntimeError(f"No compatible {name} release asset found")
    archive = BASE / asset["name"]
    fetch(asset["browser_download_url"], archive)
    if archive.name.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as tar:
            member = next((m for m in tar.getmembers() if Path(m.name).name == name), None)
            if not member:
                raise RuntimeError(f"{name} not found in archive")
            member.name = name
            tar.extract(member, BASE, filter="data")
    else:
        archive.replace(path)
    archive.unlink(missing_ok=True)
    path.chmod(0o755)
    return path



LOCK_FILE = BASE / "service.lock"
CF_METRICS = "127.0.0.1:49312"
LOG_LIMIT = 5 * 1024 * 1024


def pid_of(binary):
    """Find the process by its executable, ignoring zombies and unrelated wrappers."""
    target = str(binary.resolve())
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if (entry / "stat").read_text().split(") ", 1)[1].split()[0] == "Z":
                continue
            if os.path.realpath(entry / "exe") == target:
                return int(entry.name)
        except (OSError, ValueError, IndexError):
            continue
    return None


def port_ready(port=PORT, timeout=.5):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def rotate_log(path):
    path = BASE / path
    try:
        if path.exists() and path.stat().st_size >= LOG_LIMIT:
            old = path.with_suffix(path.suffix + ".1")
            old.unlink(missing_ok=True)
            path.replace(old)
    except OSError:
        pass


def stop_process(binary):
    pid = pid_of(binary)
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    for _ in range(30):
        if pid_of(binary) != pid:
            return
        time.sleep(.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for _ in range(10):
        if pid_of(binary) != pid:
            return
        time.sleep(.1)
    raise RuntimeError(f"Unable to stop stale process: {binary.name} (PID {pid})")


def run(binary, args, log, restart=False):
    pid = pid_of(binary)
    if pid and restart:
        stop_process(binary)
        pid = None
    if pid:
        return pid

    log_path = BASE / log
    rotate_log(log)
    with log_path.open("ab") as stream:
        proc = subprocess.Popen(
            [str(binary), *args],
            cwd=BASE,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    for _ in range(10):
        time.sleep(.2)
        if proc.poll() is not None:
            detail = log_path.read_text(errors="ignore")[-3000:]
            raise RuntimeError(detail or f"{binary.name} exited with code {proc.returncode}")
        found = pid_of(binary)
        if found:
            return found
    raise RuntimeError(f"{binary.name} started but its process could not be verified")


def tunnel_ready():
    try:
        req = urllib.request.Request(f"http://{CF_METRICS}/ready")
        with urllib.request.urlopen(req, timeout=1.5) as response:
            return response.status == 200
    except Exception:
        return False


def setup():
    # Streamlit reruns this function; serialize all service mutations across sessions.
    with LOCK_FILE.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            uid, token, domain = (str(st.secrets[k]).strip() for k in ("UUID", "TOKEN", "DOMAIN"))
            domain = domain.removeprefix("https://").removeprefix("http://").rstrip("/")
            arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
            if not uid or not token or not domain or not arch:
                raise RuntimeError("Check UUID, TOKEN, DOMAIN and CPU architecture in Secrets")

            sb = binary("SagerNet/sing-box", rf"sing-box-.*-linux-{arch}\.tar\.gz$", "sing-box")
            cf = binary("cloudflare/cloudflared", rf"cloudflared-linux-{arch}$", "cloudflared")

            path = "/" + uid[:8]
            config = {
                "log": {"level": "error"},
                "inbounds": [{
                    "type": "vless", "tag": "vless-in", "listen": "127.0.0.1",
                    "listen_port": PORT, "users": [{"uuid": uid}],
                    "transport": {"type": "ws", "path": path},
                    "multiplex": {"enabled": True, "padding": False},
                }],
                "outbounds": [{"type": "direct", "tag": "direct"}],
            }
            raw = json.dumps(config, indent=2)
            digest = hashlib.sha256(raw.encode()).hexdigest()
            stamp, cfg = BASE / "sb.sha256", BASE / "sb.json"
            config_changed = not stamp.exists() or stamp.read_text().strip() != digest
            if config_changed or not cfg.exists():
                temp_cfg = cfg.with_suffix(".json.tmp")
                temp_cfg.write_text(raw)
                temp_cfg.replace(cfg)
                check = subprocess.run(
                    [str(sb), "check", "-c", str(cfg)],
                    cwd=BASE, capture_output=True, text=True, timeout=15,
                )
                if check.returncode:
                    raise RuntimeError(check.stderr or check.stdout or "sing-box config validation failed")

            sbpid = run(sb, ["run", "-c", str(cfg)], "sing-box.log",
                        restart=config_changed or not port_ready())
            # Do not mark a configuration applied until the local listener is actually up.
            for _ in range(25):
                if port_ready():
                    break
                time.sleep(.2)
            if not port_ready():
                raise RuntimeError("sing-box process is running but local port 49999 is not accepting connections")
            stamp.write_text(digest)

            token_digest = hashlib.sha256(token.encode()).hexdigest()
            cf_stamp = BASE / "cf-token.sha256"
            cf_started = BASE / "cf-started"
            token_changed = not cf_stamp.exists() or cf_stamp.read_text().strip() != token_digest
            existing_cf = pid_of(cf)
            ready = tunnel_ready() if existing_cf and not token_changed else False
            try:
                age = time.time() - float(cf_started.read_text().strip())
            except (OSError, ValueError):
                age = 999999
            # Give a newly launched tunnel time to register; restart a persistently
            # unready tunnel no more than once per 30 seconds.
            stale_tunnel = bool(existing_cf and not ready and age > 30)
            restart_cf = token_changed or stale_tunnel or not existing_cf
            cf_args = [
                "tunnel", "--metrics", CF_METRICS, "--no-autoupdate",
                "--protocol", "auto", "run", "--token", token,
            ]
            cfpid = run(cf, cf_args, "cloudflared.log", restart=restart_cf)
            if restart_cf:
                cf_started.write_text(str(time.time()))
                for _ in range(20):
                    if tunnel_ready():
                        break
                    if pid_of(cf) != cfpid:
                        raise RuntimeError("cloudflared exited during tunnel startup; inspect cloudflared.log")
                    time.sleep(.5)
            cf_stamp.write_text(token_digest)
            return uid, domain, path, sbpid, cfpid
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def main():
    st.markdown("""
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap">
      <b style="font:800 1.2rem Manrope,sans-serif">● EcoTracker</b>
      <span style="font-size:.78rem;color:#788579;letter-spacing:.08em">PERSONAL CLIMATE DASHBOARD</span>
    </div>
    <div class="hero"><div class="eyebrow">SMALL ACTIONS. MEASURABLE CHANGE.</div>
    <h1>A lighter footprint<br>starts with you.</h1>
    <p>Build sustainable routines, track the little things that add up, and turn everyday choices into lasting impact.</p>
    <span class="pill">● YOUR DAILY IMPACT, REIMAGINED</span></div>
    <div class="section">01 / Impact overview · illustrative demo data</div>
    """, unsafe_allow_html=True)
    cols = st.columns(3)
    for col, label, value, delta in zip(cols, ["CO₂ avoided", "Water saved", "Car-free distance"], ["12.8 kg", "180 L", "42.5 km"], ["+8.4%", "+12.0%", "+6.2%"]):
        col.metric(label, value, delta)

    left, right = st.columns([1.1, .9], gap="large")
    with left:
        st.markdown('<div class="section">02 / Daily check-in</div>', unsafe_allow_html=True)
        with st.container(border=True):
            st.subheader("Make today count")
            st.caption("Log your choices to calculate a simple daily habit score.")
            travel = st.selectbox("How did you get around?", ["Walking", "Cycling", "Public transit", "Electric vehicle", "Fuel-powered vehicle"])
            habits = st.multiselect("Which habits did you complete?", ["Plant-forward meal", "Avoided food waste", "Sorted recycling", "Used reusables", "Saved energy"])
            score = min(100, {"Walking":40,"Cycling":40,"Public transit":30,"Electric vehicle":20,"Fuel-powered vehicle":0}[travel] + 12 * len(habits))
            st.markdown('<div class="section">YOUR DAILY ECO SCORE</div>', unsafe_allow_html=True)
            st.progress(score / 100)
            st.markdown(f"<h2 style='font-size:2.5rem'>{score}<span style='font-size:1rem;color:#788579'> / 100 points</span></h2>", unsafe_allow_html=True)
            st.caption("A motivational habit score, not a scientific carbon calculation.")
            if st.button("Save today's check-in", use_container_width=True):
                st.session_state.update(saved_score=score, checked_in=True)
                st.success(f"Saved for this session · {score} points")
            if st.session_state.get("checked_in"):
                st.caption(f"Latest saved score: {st.session_state['saved_score']} / 100")

    with right:
        st.markdown('<div class="section">03 / Your next small win</div>', unsafe_allow_html=True)
        st.markdown("""
        <div class="impact"><div class="eyebrow" style="color:#315D3C">TODAY'S FOCUS</div>
        <h2>Choose reuse.</h2><p>Bring a bottle, cup or shopping bag. Small habits become powerful when repeated.</p><div style="font-size:2.2rem">↗</div></div>
        <div class="tip"><b>↗ &nbsp; Move with intention</b><p>Walk, cycle or take public transit when practical.</p></div>
        <div class="tip"><b>✳ &nbsp; Waste less food</b><p>Plan a meal and use what you already have.</p></div>
        <div class="tip"><b>⌁ &nbsp; Use energy thoughtfully</b><p>Switch off unused lights and devices.</p></div>
        """, unsafe_allow_html=True)

    st.markdown('<div class="footer">ECOTRACKER · MAKE BETTER HABITS VISIBLE<br>Demo metrics are illustrative, not measured personal impact.</div>', unsafe_allow_html=True)

    with st.expander("Settings"):
        with st.form("admin"):
            password = st.text_input("Access code", type="password")
            login = st.form_submit_button("Unlock", use_container_width=True)
        if login:
            st.session_state.admin_ok = password == str(st.secrets.get("MEMBER_CODE", "green2026"))
            st.session_state.show_node = False
            if not st.session_state.admin_ok:
                st.error("Invalid access code.")
        if st.session_state.get("admin_ok"):
            st.success("Access granted")
            if st.button("◉", help="Reveal or hide node details"):
                st.session_state.show_node = not st.session_state.get("show_node", False)
            if st.session_state.get("show_node"):
                uid, domain, path, sbpid, cfpid = setup()
                link = f"vless://{uid}@{domain}:443?{urlencode({'encryption':'none','type':'ws','host':domain,'path':path,'security':'tls','sni':domain,'fp':'chrome'})}#EcoTracker"
                st.text_input("VLESS link", value=link)
                st.json({"server":domain,"port":443,"uuid":uid,"network":"ws","path":path,"tls":True,"multiplex":True,"sing_box_pid":sbpid,"cloudflared_pid":cfpid})
        else:
            st.caption("Connection details remain hidden until access is verified.")


try:
    main()
    if all(k in st.secrets for k in ("UUID", "TOKEN", "DOMAIN")):
        setup()
except Exception as e:
    st.error("Service initialization failed.")
    st.code(str(e))
