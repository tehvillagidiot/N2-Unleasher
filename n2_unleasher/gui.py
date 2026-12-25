"""Native GTK3 GUI for N2-Unleasher (ODROID-N2 / N2+ OC & Monitoring Suite)."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime

from n2_unleasher import APP_NAME, CREDITS, LICENSE, LICENSE_URL, VERSION
from n2_unleasher import gpu_stress as gs
from n2_unleasher import hardware as hw
from n2_unleasher import mlucas_stress as ms

REFRESH_STEPS_MS = [500, 1000, 1500, 2000]
CONFIRM_TIMEOUT_S = 15


class _HelperDaemonClient:
    """Maintains a single pkexec-authenticated n2-unleasher-helper --daemon process."""

    def __init__(self, helper_path):
        self.helper_path = helper_path
        self.proc = None
        self._lock = threading.Lock()
        self.authenticated = False

    def is_alive(self):
        return self.proc is not None and self.proc.poll() is None and self.authenticated

    def start_auth(self):
        with self._lock:
            if self.is_alive():
                return True, "Already authenticated"
            if not self.helper_path:
                return False, "n2-unleasher-helper not found."
            if os.geteuid() == 0:
                cmd = [self.helper_path, "--daemon"]
            else:
                pkexec = shutil.which("pkexec")
                if not pkexec:
                    return False, "pkexec not found."
                cmd = [pkexec, self.helper_path, "--daemon"]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                )
            except Exception as exc:
                return False, str(exc)

            assert proc.stdout is not None
            ready_line = proc.stdout.readline().strip()
            if not ready_line:
                rc = proc.wait()
                err = (proc.stderr.read() if proc.stderr else "").strip()
                if rc in (126, 127):
                    return False, "Authentication cancelled."
                return False, err or f"Helper daemon exited with code {rc}"
            try:
                msg = json.loads(ready_line)
            except json.JSONDecodeError:
                proc.terminate()
                return False, f"Unexpected helper handshake: {ready_line}"
            if not msg.get("ready"):
                proc.terminate()
                return False, msg.get("error", "Helper daemon refused to start.")
            self.proc = proc
            self.authenticated = True
            return True, f"Authenticated (helper PID {msg.get('pid')})"

    def call(self, args_list):
        if not self.is_alive():
            return {"ok": False, "error": "Not authenticated"}
        with self._lock:
            if not self.is_alive():
                return {"ok": False, "error": "Helper daemon disconnected"}
            cmd = str(args_list[0])
            rest = [str(a) for a in args_list[1:]]
            payload = json.dumps({"cmd": cmd, "args": rest}) + "\n"
            try:
                assert self.proc.stdin is not None and self.proc.stdout is not None
                self.proc.stdin.write(payload)
                self.proc.stdin.flush()
                line = self.proc.stdout.readline().strip()
                if not line:
                    self.authenticated = False
                    return {"ok": False, "error": "Helper daemon closed unexpectedly."}
                return json.loads(line)
            except Exception as exc:
                self.authenticated = False
                return {"ok": False, "error": str(exc)}

    def close(self):
        with self._lock:
            proc = self.proc
            self.proc = None
            self.authenticated = False
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                proc.stdin.flush()
                proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def find_helper():
    here = os.path.dirname(os.path.realpath(__file__))
    # Prefer the helper installed alongside the running launcher (e.g. /usr/bin from the .deb)
    launcher_dir = os.path.dirname(os.path.realpath(sys.argv[0])) if sys.argv and sys.argv[0] else ""
    candidates = [
        os.path.join(launcher_dir, "n2-unleasher-helper") if launcher_dir else "",
        os.path.expanduser("~/.local/bin/n2-unleasher-helper"),
        "/usr/local/bin/n2-unleasher-helper",
        shutil.which("n2-unleasher-helper") or "",
        os.path.join(here, "helper.py"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def run_selftest():
    """Headless verification mode (no X11/DISPLAY required)."""
    print(f"=== {APP_NAME} v{VERSION} GUI Self-Test ===")
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf, Gtk  # noqa: F401

        print("GTK3 + GdkPixbuf : OK")
    except Exception as exc:
        print(f"FAIL: GTK3/GdkPixbuf import failed: {exc}")
        return 1

    assert len(CREDITS) >= 9, f"Expected >= 9 credits, got {len(CREDITS)}"
    assert all(item.get("links") for item in CREDITS), "All credits must include clickable links"
    print(f"Credits          : OK ({len(CREDITS)} projects credited with links)")

    board = hw.detect_board_info()
    print(
        f"Board            : {board['label']} ({board['model']}) | "
        f"Caps: big {board['big_cap_mhz']} / LITTLE {board['little_cap_mhz']} MHz @ {board['max_mv']} mV"
    )
    therms = hw.get_thermal_zones()
    cpu_t = f"{therms['cpu']:.1f} C" if therms["cpu"] is not None else "N/A"
    ddr_t = f"{therms['ddr']:.1f} C" if therms["ddr"] is not None else "N/A"
    print(f"Temperatures     : CPU={cpu_t}, DDR={ddr_t}")
    volts = hw.get_vddcpu_voltages()
    print("Voltages         : " + (", ".join(f"{k}={v} mV" for k, v in volts.items()) or "N/A"))
    print(f"Boost            : {hw.get_boost_state()}")

    s1 = hw.read_proc_stat_cpus()
    time.sleep(0.2)
    s2 = hw.read_proc_stat_cpus()
    for c in hw.discover_cores():
        info = hw.read_core_freq_info(c["cpufreq_dir"])
        load = hw.calc_load_pct(s1.get(c["id"]), s2.get(c["id"]))
        print(
            f"  cpu{c['id']} ({c['tier']:<6}): {info['cur_mhz']} MHz "
            f"(cap {info['scale_max_mhz']}/{info['max_mhz']}, gov={info['gov']}, load={load:.1f}%)"
        )

    gpu = hw.get_gpu_info()
    if gpu:
        print(
            f"  GPU (Mali)     : {gpu['cur_mhz']} MHz "
            f"(cap {gpu['max_mhz']}/{gpu['hw_max_mhz']}, gov={gpu['gov']})"
        )
    ovs = hw.get_overlay_statuses(board)
    print(
        f"Overlays         : CPU(inst={ovs['cpu_installed']}, live={ovs['cpu_live']}, legacy={ovs['cpu_legacy']}) "
        f"GPU(inst={ovs['gpu_installed']}, live={ovs['gpu_live']})"
    )
    print(f"Helper path      : {find_helper()}")

    gpu_ok, gpu_msg = gs.selftest_gpu_stress()
    print(f"GPU 3D test      : {'PASS' if gpu_ok else 'FAIL'} ({gpu_msg})")
    if not gpu_ok:
        return 1

    ml_ok, ml_msg = ms.selftest_mlucas()
    print(f"Mlucas FFT test  : {'PASS' if ml_ok else 'FAIL'} ({ml_msg})")
    if not ml_ok:
        return 1

    print("Self-test        : ALL CHECKS PASSED")
    return 0


def launch_gui():
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

    CSS = b"""
    .header-bar {
        background-color: #161b22;
        color: #e6edf3;
        padding: 8px 12px;
        border-radius: 6px;
    }
    .header-bar label {
        color: #e6edf3;
    }
    .board-pill {
        background-color: #1f6feb;
        color: #ffffff;
        padding: 2px 8px;
        border-radius: 10px;
        font-weight: bold;
        font-size: 9pt;
    }
    .boost-on {
        background-color: #1f6f3d;
        color: #ffffff;
        padding: 2px 8px;
        border-radius: 10px;
        font-weight: bold;
        font-size: 9pt;
    }
    .boost-off {
        background-color: #57606a;
        color: #ffffff;
        padding: 2px 8px;
        border-radius: 10px;
        font-weight: bold;
        font-size: 9pt;
    }
    .badge-ok {
        background-color: #1f6f3d;
        color: #ffffff;
        padding: 3px 10px;
        border-radius: 10px;
        font-weight: bold;
    }
    .badge-err {
        background-color: #b62324;
        color: #ffffff;
        padding: 3px 10px;
        border-radius: 10px;
        font-weight: bold;
    }
    .temp-ok { color: #56d364; font-weight: bold; }
    .temp-warn { color: #e3b341; font-weight: bold; }
    .temp-hot { color: #ff7b72; font-weight: bold; }
    .core-card {
        background-color: #f6f8fa;
        border: 1px solid #d0d7de;
        border-radius: 6px;
        padding: 6px 10px;
    }
    .core-card-big {
        background-color: #eef6ff;
        border: 1px solid #9ecbff;
        border-radius: 6px;
        padding: 6px 10px;
    }
    .core-card-gpu {
        background-color: #f5f0ff;
        border: 1px solid #c297ff;
        border-radius: 6px;
        padding: 6px 10px;
    }
    .freq-big { font-family: monospace; font-size: 13pt; font-weight: bold; color: #0969da; }
    .freq-little { font-family: monospace; font-size: 13pt; font-weight: bold; color: #1f6f3d; }
    .freq-gpu { font-family: monospace; font-size: 13pt; font-weight: bold; color: #8250df; }
    .mono { font-family: monospace; font-size: 9pt; }
    .warn-box {
        background-color: #fff8c5;
        border: 1px solid #d4a72c;
        border-radius: 6px;
        padding: 8px 10px;
        color: #24292f;
    }
    .danger-box {
        background-color: #ffebe9;
        border: 1px solid #cf222e;
        border-radius: 6px;
        padding: 8px 10px;
        color: #24292f;
    }
    .info-box {
        background-color: #ddf4ff;
        border: 1px solid #54aeff;
        border-radius: 6px;
        padding: 8px 10px;
        color: #24292f;
    }
    .credit-card {
        background-color: #f6f8fa;
        border: 1px solid #d0d7de;
        border-radius: 6px;
        padding: 8px 12px;
    }
    .preview-frame {
        background-color: #0d1117;
        border: 1px solid #30363d;
        border-radius: 6px;
        padding: 4px;
    }
    progressbar trough, progressbar progress {
        min-height: 18px;
        border-radius: 4px;
    }
    """

    class N2UnleasherWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title=f"{APP_NAME} v{VERSION} — ODROID-N2 / N2+ Suite")
            self.set_default_size(980, 740)
            self.set_border_width(8)
            self.connect("delete-event", self.on_close)
            self.connect("key-press-event", self._on_window_key_press)

            provider = Gtk.CssProvider()
            provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(
                self.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

            self.board = hw.detect_board_info()
            self.cores = hw.discover_cores()
            self.helper_path = find_helper()
            self.daemon = _HelperDaemonClient(self.helper_path)
            self.prev_stat = hw.read_proc_stat_cpus()
            self.min_seen = {}
            self.max_seen = {}
            self.gpu_min_seen = None
            self.gpu_max_seen = None
            self.paused = False
            self.interval_ms = REFRESH_STEPS_MS[0]
            self.timer_id = None
            self.core_widgets = {}
            self.cpu_ctrl_widgets = {}
            self.dram_last_root_info = None
            self._active_dram_mhz = 1320

            # Stress runners
            self.mlucas_runner = ms.MlucasRunner(
                on_worker_update=self._on_mlucas_worker_update,
                on_worker_log=self._on_mlucas_worker_log,
                on_summary_log=self._on_mlucas_summary_log,
                on_error=self._on_mlucas_error,
                on_all_done=self._on_mlucas_done,
            )
            self.mlucas_iters = {}
            self.gpu_runner = None
            self._preview_pending = False

            self._build_ui()
            self._tick()
            self._refresh_config_tabs()
            self._restart_timer()

            ram_note = (
                f"RAM DDR4-3000 ({hw.DRAM_FREQ_LADDER[-1]} MHz)"
                if self.board.get("ram_oc_supported", True)
                else f"RAM {self.board.get('ram_type', 'LPDDR4')} (readout only)"
            )
            self._log(
                f"Detected {self.board['label']} ({self.board['model']}, {self.board.get('ram_type', 'DDR4')}). "
                f"Caps: big {self.board['big_cap_mhz']} MHz / LITTLE {self.board['little_cap_mhz']} MHz @ {self.board['max_mv']} mV, "
                f"GPU {hw.GPU_CAP_MHZ} MHz, {ram_note}."
            )
            if not self.helper_path:
                self._log("ERROR: n2-unleasher-helper not found! Privileged actions disabled.")
            else:
                GLib.idle_add(self._kickoff_startup_auth)

        def _build_ui(self):
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.add(root)

            # --- Persistent Top Telemetry Header ---
            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hdr.get_style_context().add_class("header-bar")
            root.pack_start(hdr, False, False, 0)

            lbl_app = Gtk.Label()
            lbl_app.set_markup(f"<b>{APP_NAME}</b> v{VERSION}")
            hdr.pack_start(lbl_app, False, False, 0)

            lbl_board = Gtk.Label(label=self.board["label"])
            lbl_board.get_style_context().add_class("board-pill")
            hdr.pack_start(lbl_board, False, False, 0)

            self.lbl_cpu_temp = Gtk.Label(label="CPU: -- °C")
            hdr.pack_start(self.lbl_cpu_temp, False, False, 0)

            self.lbl_ddr_temp = Gtk.Label(label="DDR: -- °C")
            hdr.pack_start(self.lbl_ddr_temp, False, False, 0)

            self.lbl_volts = Gtk.Label(label="")
            self.lbl_volts.get_style_context().add_class("mono")
            hdr.pack_start(self.lbl_volts, True, True, 0)

            self.lbl_hdr_gpu = Gtk.Label(label="GPU: -- MHz")
            self.lbl_hdr_gpu.get_style_context().add_class("mono")
            hdr.pack_start(self.lbl_hdr_gpu, False, False, 0)

            self.lbl_hdr_ram = Gtk.Label(label="RAM: -- MHz")
            self.lbl_hdr_ram.get_style_context().add_class("mono")
            hdr.pack_start(self.lbl_hdr_ram, False, False, 0)

            self.lbl_boost = Gtk.Label(label="Boost: ?")
            hdr.pack_start(self.lbl_boost, False, False, 0)

            self.btn_admin = Gtk.Button(label="Admin: Connecting...")
            self.btn_admin.connect("clicked", lambda *_: self._kickoff_startup_auth(force=True))
            hdr.pack_start(self.btn_admin, False, False, 0)

            # Compact controls strip
            strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            root.pack_start(strip, False, False, 0)

            strip.pack_start(Gtk.Label(label="Refresh:"), False, False, 0)
            self.combo_refresh = Gtk.ComboBoxText()
            for ms_val in REFRESH_STEPS_MS:
                self.combo_refresh.append(str(ms_val), f"{ms_val} ms")
            self.combo_refresh.set_active_id(str(self.interval_ms))
            self.combo_refresh.connect("changed", self._on_refresh_changed)
            strip.pack_start(self.combo_refresh, False, False, 0)

            chk_ontop = Gtk.CheckButton(label="Always on top")
            chk_ontop.connect("toggled", lambda cb: self.set_keep_above(cb.get_active()))
            strip.pack_start(chk_ontop, False, False, 0)

            strip.pack_start(Gtk.Label(label=""), True, True, 0)

            self.btn_pause = Gtk.ToggleButton(label="Pause Monitor")
            self.btn_pause.connect("toggled", self._on_pause_toggled)
            strip.pack_start(self.btn_pause, False, False, 0)

            btn_reset = Gtk.Button(label="Reset Peaks")
            btn_reset.connect("clicked", self._on_reset_peaks)
            strip.pack_start(btn_reset, False, False, 0)

            # --- 7-Tab Notebook ---
            self.notebook = Gtk.Notebook()
            self.notebook.set_scrollable(True)
            root.pack_start(self.notebook, True, True, 0)

            self.notebook.append_page(self._build_monitor_tab(), Gtk.Label(label="Live Monitor"))
            self.notebook.append_page(self._build_cpu_tab(), Gtk.Label(label="CPU Overclock"))
            self.notebook.append_page(self._build_gpu_tab(), Gtk.Label(label="GPU Overclock"))
            self.notebook.append_page(self._build_ram_tab(), Gtk.Label(label="RAM Overclock & Timings"))
            self.stress_page_idx = self.notebook.append_page(
                self._build_stress_tab(), Gtk.Label(label="Stress Tests")
            )
            self.notebook.append_page(self._build_system_tab(), Gtk.Label(label="System & Safety"))
            self.notebook.append_page(self._build_about_tab(), Gtk.Label(label="About & Credits"))

            # --- Activity Log ---
            log_frame = Gtk.Frame(label=" Activity Log ")
            log_frame.set_size_request(-1, 105)
            self.log_view = Gtk.TextView()
            self.log_view.set_editable(False)
            self.log_view.set_cursor_visible(False)
            self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.log_view.get_style_context().add_class("mono")
            self.log_buf = self.log_view.get_buffer()
            self.log_scroll = Gtk.ScrolledWindow()
            self.log_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            self.log_scroll.add(self.log_view)
            log_frame.add(self.log_scroll)
            root.pack_start(log_frame, False, False, 0)

        # --- Tab 1: Live Monitor ---
        def _build_monitor_tab(self):
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
            scroll.add(box)

            for c in self.cores:
                cid = c["id"]
                card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                card.get_style_context().add_class(
                    "core-card-big" if c["tier"] == "big" else "core-card"
                )
                box.pack_start(card, False, False, 0)

                nbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                nbox.set_size_request(135, -1)
                lid = Gtk.Label(xalign=0)
                lid.set_markup(f"<b>CPU {cid}</b>")
                lcl = Gtk.Label(label=c["label"], xalign=0)
                lcl.get_style_context().add_class("mono")
                nbox.pack_start(lid, False, False, 0)
                nbox.pack_start(lcl, False, False, 0)
                card.pack_start(nbox, False, False, 0)

                lfreq = Gtk.Label(label="---- MHz", xalign=1)
                lfreq.set_size_request(110, -1)
                lfreq.get_style_context().add_class(
                    "freq-big" if c["tier"] == "big" else "freq-little"
                )
                card.pack_start(lfreq, False, False, 0)

                mbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                pbar = Gtk.ProgressBar()
                pbar.set_show_text(True)
                mbox.pack_start(pbar, False, False, 0)
                lmeta = Gtk.Label(xalign=0)
                lmeta.get_style_context().add_class("mono")
                mbox.pack_start(lmeta, False, False, 0)
                card.pack_start(mbox, True, True, 0)

                lload = Gtk.Label(label=" --.-%", xalign=1)
                lload.set_size_request(68, -1)
                lload.get_style_context().add_class("mono")
                card.pack_start(lload, False, False, 0)

                self.core_widgets[cid] = {
                    "freq": lfreq,
                    "pbar": pbar,
                    "meta": lmeta,
                    "load": lload,
                }

            gcard = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            gcard.get_style_context().add_class("core-card-gpu")
            box.pack_start(gcard, False, False, 4)

            gnbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            gnbox.set_size_request(135, -1)
            lgtitle = Gtk.Label(xalign=0)
            lgtitle.set_markup("<b>Mali-G52 GPU</b>")
            lgsub = Gtk.Label(label="ffe40000.gpu", xalign=0)
            lgsub.get_style_context().add_class("mono")
            gnbox.pack_start(lgtitle, False, False, 0)
            gnbox.pack_start(lgsub, False, False, 0)
            gcard.pack_start(gnbox, False, False, 0)

            self.lbl_gpu_freq = Gtk.Label(label="---- MHz", xalign=1)
            self.lbl_gpu_freq.set_size_request(110, -1)
            self.lbl_gpu_freq.get_style_context().add_class("freq-gpu")
            gcard.pack_start(self.lbl_gpu_freq, False, False, 0)

            gmbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            self.gpu_pbar = Gtk.ProgressBar()
            self.gpu_pbar.set_show_text(True)
            gmbox.pack_start(self.gpu_pbar, False, False, 0)
            self.lbl_gpu_meta = Gtk.Label(xalign=0)
            self.lbl_gpu_meta.get_style_context().add_class("mono")
            gmbox.pack_start(self.lbl_gpu_meta, False, False, 0)
            gcard.pack_start(gmbox, True, True, 0)

            lbl_gpu_tag = Gtk.Label(label="GPU  ", xalign=1)
            lbl_gpu_tag.set_size_request(68, -1)
            lbl_gpu_tag.get_style_context().add_class("mono")
            gcard.pack_start(lbl_gpu_tag, False, False, 0)

            return scroll

        # --- Tab 2: CPU Overclock ---
        def _build_cpu_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=10)

            banner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            banner.get_style_context().add_class("info-box")
            lb = Gtk.Label(xalign=0, wrap=True)
            lb.set_markup(
                f"<b>{self.board['label']} CPU Limits:</b>  "
                f"Big (Cortex-A73): up to <b>{self.board['big_cap_mhz']} MHz</b>  |  "
                f"LITTLE (Cortex-A53): up to <b>{self.board['little_cap_mhz']} MHz</b>  |  "
                f"Max rail voltage: <b>{self.board['max_mv']} mV</b>\n"
                "Turbo-mode OPPs stay disabled at boot (boost=0). To keep idle downclocking while using boost clocks, "
                "use the <b>ondemand</b> governor with Min Freq set to <b>1000 MHz</b> "
                "(mainline Linux <b>schedutil</b> caps at the non-boost boot frequency)."
            )
            banner.pack_start(lb, False, False, 0)
            box.pack_start(banner, False, False, 0)

            self.lbl_cpu_ov_status = Gtk.Label(xalign=0)
            self.lbl_cpu_ov_status.get_style_context().add_class("mono")
            box.pack_start(self.lbl_cpu_ov_status, False, False, 0)

            grid = Gtk.Grid(column_spacing=12, row_spacing=10)
            box.pack_start(grid, False, False, 0)

            topo = hw.get_cpu_topology()
            for col_idx, pol in enumerate(topo):
                pname = pol["policy"]
                cap_mhz = (
                    self.board["big_cap_mhz"]
                    if pol["tier"] == "big"
                    else self.board["little_cap_mhz"]
                )
                frame = Gtk.Frame(
                    label=f" {pname} — {pol['label']} (CPUs {pol['cpus']}, cap {cap_mhz} MHz) "
                )
                inner = Gtk.Grid(column_spacing=8, row_spacing=8, margin=10)
                frame.add(inner)

                inner.attach(Gtk.Label(label="Governor:", xalign=0), 0, 0, 1, 1)
                c_gov = Gtk.ComboBoxText()
                inner.attach(c_gov, 1, 0, 1, 1)

                inner.attach(Gtk.Label(label="Min Freq:", xalign=0), 0, 1, 1, 1)
                c_min = Gtk.ComboBoxText()
                inner.attach(c_min, 1, 1, 1, 1)

                inner.attach(Gtk.Label(label="Max Freq:", xalign=0), 0, 2, 1, 1)
                c_max = Gtk.ComboBoxText()
                inner.attach(c_max, 1, 2, 1, 1)

                self.cpu_ctrl_widgets[pname] = {
                    "tier": pol["tier"],
                    "gov": c_gov,
                    "min": c_min,
                    "max": c_max,
                }
                grid.attach(frame, col_idx, 0, 1, 1)

            prow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            prow.pack_start(Gtk.Label(label="Presets:"), False, False, 0)
            b_safe = Gtk.Button(label="Safe Stock (Boost OFF)")
            b_safe.connect("clicked", lambda *_: self._apply_cpu_preset("stock"))
            b_dyn = Gtk.Button(label="Dynamic Boost (ondemand)")
            b_dyn.connect("clicked", lambda *_: self._apply_cpu_preset("dynamic_oc"))
            b_nb = Gtk.Button(label="Max Non-Boost (perf)")
            b_nb.connect("clicked", lambda *_: self._apply_cpu_preset("nonboost_perf"))
            b_apply = Gtk.Button(label="Apply CPU Settings")
            b_apply.get_style_context().add_class("suggested-action")
            b_apply.connect("clicked", self._on_apply_cpu)
            b_dis_boost = Gtk.Button(label="Disable Boost")
            b_dis_boost.connect("clicked", self._on_disable_boost)

            prow.pack_start(b_safe, False, False, 0)
            prow.pack_start(b_dyn, False, False, 0)
            prow.pack_start(b_nb, False, False, 0)
            prow.pack_start(Gtk.Label(label=""), True, True, 0)
            prow.pack_start(b_dis_boost, False, False, 0)
            prow.pack_start(b_apply, False, False, 0)
            box.pack_start(prow, False, False, 0)

            orow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            b_inst = Gtk.Button(
                label=f"Install {self.board['label']} CPU Turbo Overlay (reboot required)"
            )
            b_inst.connect(
                "clicked",
                lambda *_: self._run_helper_action(
                    ["install-cpu-overlay"], "Install CPU Turbo Overlay"
                ),
            )
            b_rem = Gtk.Button(label="Uninstall CPU Turbo Overlay")
            b_rem.connect(
                "clicked",
                lambda *_: self._run_helper_action(
                    ["remove-cpu-overlay"], "Uninstall CPU Turbo Overlay"
                ),
            )
            orow.pack_start(b_inst, False, False, 0)
            orow.pack_start(b_rem, False, False, 0)
            b_cpu_stress = Gtk.Button(label="Open CPU Stress Test (Mlucas)")
            b_cpu_stress.connect(
                "clicked", lambda *_: self._open_stress_test("mlucas", "small")
            )
            orow.pack_end(b_cpu_stress, False, False, 0)
            box.pack_start(orow, False, False, 0)

            return box

        # --- Tab 3: GPU Overclock ---
        def _build_gpu_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=10)

            wbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            wbox.get_style_context().add_class("warn-box")
            lw = Gtk.Label(xalign=0, wrap=True)
            lw.set_markup(
                "<b>WARNING — Mali-G52 GPU Overclocking (up to 1000 MHz):</b>\n"
                "Stock max is <b>800 MHz</b> (fixed <i>fclk_div2p5</i>). Frequencies above 800 MHz "
                "reparent <i>cts_mali_clk</i> onto <b>GP0_PLL</b> at fixed <b>VDDEE (~800 mV)</b>. "
                "Silicon stability typically tops out around 850–950 MHz. Click <b>Open 3D GPU Stress Test</b> "
                "below to verify stability."
            )
            wbox.pack_start(lw, False, False, 0)
            box.pack_start(wbox, False, False, 0)

            self.lbl_gpu_ov_status = Gtk.Label(xalign=0)
            self.lbl_gpu_ov_status.get_style_context().add_class("mono")
            box.pack_start(self.lbl_gpu_ov_status, False, False, 0)

            grid = Gtk.Grid(column_spacing=10, row_spacing=8, margin=4)
            grid.attach(Gtk.Label(label="GPU Governor:", xalign=0), 0, 0, 1, 1)
            self.combo_gpu_gov = Gtk.ComboBoxText()
            grid.attach(self.combo_gpu_gov, 1, 0, 1, 1)

            grid.attach(Gtk.Label(label="GPU Max Frequency (cap 1000 MHz):", xalign=0), 0, 1, 1, 1)
            self.combo_gpu_max = Gtk.ComboBoxText()
            grid.attach(self.combo_gpu_max, 1, 1, 1, 1)
            box.pack_start(grid, False, False, 0)

            brow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            b_apply_gpu = Gtk.Button(label="Apply GPU Settings (15s auto-revert)")
            b_apply_gpu.get_style_context().add_class("suggested-action")
            b_apply_gpu.connect("clicked", self._on_apply_gpu)
            b_inst_gpu = Gtk.Button(label="Install GPU 1000 MHz Overlay (reboot required)")
            b_inst_gpu.connect(
                "clicked",
                lambda *_: self._run_helper_action(
                    ["install-gpu-overlay"], "Install GPU 1000 MHz Overlay"
                ),
            )
            b_rem_gpu = Gtk.Button(label="Uninstall GPU Overlay")
            b_rem_gpu.connect(
                "clicked",
                lambda *_: self._run_helper_action(
                    ["remove-gpu-overlay"], "Uninstall GPU Overlay"
                ),
            )
            brow.pack_start(b_apply_gpu, False, False, 0)
            brow.pack_start(b_inst_gpu, False, False, 0)
            brow.pack_start(b_rem_gpu, False, False, 0)
            b_gpu_stress = Gtk.Button(label="Open 3D GPU Stress Test")
            b_gpu_stress.connect(
                "clicked", lambda *_: self._open_stress_test("gpu")
            )
            brow.pack_end(b_gpu_stress, False, False, 0)
            box.pack_start(brow, False, False, 0)

            return box

        # --- Tab 4: RAM Overclock & Timings ---
        def _build_ram_tab(self):
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)
            scroll.add(box)

            dbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            dbox.get_style_context().add_class("danger-box")
            ld = Gtk.Label(xalign=0, wrap=True)
            ld.set_markup(
                "<b>EXPERIMENTAL WARNING — BL2 DDR4 Overclocking &amp; Timing Straps:</b>\n"
                "• Patches <b>ddr_set_t</b> inside BL2 (sectors 1..128 on boot SD/eMMC; MBR sector 0 &amp; SPI flash are untouched).\n"
                f"• {self.board.get('ram_type', 'DDR4')} voltage is fixed at {self.board.get('ram_voltage_v', '1.2 V')}.\n"
                "• <b>BL2 + FIP Pairing Warning:</b> BL2 (sectors 1..128) must match the U-Boot/FIP in sectors 129+ on your SD card. "
                "Always back up <b>your own board's stock 64 KB BL2</b> and copy it off this SD card (USB drive / PC) "
                "before overclocking — especially on ODROID-N2+ or non-Armbian images.\n"
                "• Unstable RAM can fail boot or silently corrupt data — click <b>Open RAM Stress Test (Mlucas Large FFTs)</b> below.\n"
                "• External recovery on Windows: <b>recovery\\restore-bl2-sd.ps1</b>."
            )
            dbox.pack_start(ld, False, False, 0)
            box.pack_start(dbox, False, False, 0)

            ram_oc_disabled = not self.board.get("ram_oc_supported", True)
            if ram_oc_disabled:
                lbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                lbox.get_style_context().add_class("info-box")
                ll = Gtk.Label(xalign=0, wrap=True)
                ll.set_markup(
                    f"<b>{self.board['label']} uses {self.board.get('ram_type', 'LPDDR4')} memory.</b> "
                    "RAM overclocking is disabled on this board (live PLL &amp; DMC timing readout only)."
                )
                lbox.pack_start(ll, False, False, 0)
                box.pack_start(lbox, False, False, 0)

            status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            b_read = Gtk.Button(label="Refresh Live DRAM PLL, DMC Timings & BL2 Straps")
            b_read.connect("clicked", self._on_read_dram_status)
            status_row.pack_start(b_read, False, False, 0)
            b_ram_stress = Gtk.Button(label="Open RAM Stress Test (Mlucas Large FFTs)")
            b_ram_stress.connect(
                "clicked", lambda *_: self._open_stress_test("mlucas", "large")
            )
            status_row.pack_end(b_ram_stress, False, False, 0)
            box.pack_start(status_row, False, False, 0)

            self.lbl_dram_status = Gtk.Label(
                label=(
                    "Live DRAM PLL : (reading automatically after startup auth...)\n"
                    "DMC Timings   : -\n"
                    "BL2 Clock     : -\n"
                    "BL2 Straps    : -\n"
                    "BL2 Electric  : -\n"
                    "Stock Backup  : -"
                ),
                xalign=0,
                selectable=True,
            )
            self.lbl_dram_status.get_style_context().add_class("mono")
            box.pack_start(self.lbl_dram_status, False, False, 0)

            # BL2 Backup & Unlock Gate (required before enabling RAM OC flashing)
            self.dram_lock_box = None
            self.lbl_dram_lock = None
            self._ram_oc_disabled = ram_oc_disabled
            self._dram_oc_unlocked = False
            if not ram_oc_disabled:
                lock_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                lock_box.get_style_context().add_class("warn-box")
                self.dram_lock_box = lock_box
                self.lbl_dram_lock = Gtk.Label(xalign=0, wrap=True, selectable=True)
                self.lbl_dram_lock.set_markup(
                    "<b>Step 1 — Back Up Your Stock BL2 to Unlock RAM Overclocking (LOCKED)</b>\n"
                    "Save a verified 64 KB copy of this board's stock BL2 to a safe location "
                    "(then copy it <b>off the SD card</b> to a USB drive, PC, or network share so "
                    "<b>restore-bl2-sd.ps1</b> can restore it if the board fails to boot)."
                )
                lock_box.pack_start(self.lbl_dram_lock, False, False, 0)
                lock_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                b_bak = Gtk.Button(label="Save Stock BL2 Backup & Unlock RAM OC...")
                b_bak.get_style_context().add_class("suggested-action")
                b_bak.connect("clicked", self._on_backup_dram_bl2)
                b_unl = Gtk.Button(label="I Already Backed Up Externally (Unlock)")
                b_unl.connect("clicked", self._on_unlock_dram_external)
                lock_btns.pack_start(b_bak, False, False, 0)
                lock_btns.pack_start(b_unl, False, False, 0)
                lock_box.pack_start(lock_btns, False, False, 0)
                box.pack_start(lock_box, False, False, 0)

            # Frequency frame
            fframe = Gtk.Frame(label=" DRAM Frequency (BL2 dram_freq, cap DDR4-3000) ")
            fbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
            fframe.add(fbox)

            frow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            frow.pack_start(Gtk.Label(label="Target DRAM Clock:"), False, False, 0)
            self.combo_dram = Gtk.ComboBoxText()
            for mhz in hw.DRAM_FREQ_LADDER:
                note = hw.DRAM_FREQ_NOTES.get(mhz, "")
                self.combo_dram.append(str(mhz), f"{mhz} MHz — {note}")
            self.combo_dram.set_active_id("1320")
            self.combo_dram.connect("changed", self._on_timing_bin_changed)
            frow.pack_start(self.combo_dram, True, True, 0)
            fbox.pack_start(frow, False, False, 0)

            brow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.btn_dram_flash = Gtk.Button(label="Flash BL2 DRAM Frequency (reboot required)")
            self.btn_dram_flash.get_style_context().add_class("destructive-action")
            self.btn_dram_flash.set_sensitive(False)
            self.btn_dram_flash.connect("clicked", self._on_flash_dram)
            self.btn_dram_restore = Gtk.Button(label="Restore Stock BL2")
            self.btn_dram_restore.set_sensitive(not ram_oc_disabled)
            self.btn_dram_restore.connect("clicked", self._on_restore_dram)
            brow.pack_start(self.btn_dram_flash, False, False, 0)
            brow.pack_start(self.btn_dram_restore, False, False, 0)
            fbox.pack_start(brow, False, False, 0)
            box.pack_start(fframe, False, False, 0)

            # Timing Straps frame (CL18+ only, 350ns/550ns tRFC only, 2T enforced)
            tframe = Gtk.Frame(label=" BL2 Timing Straps (Experimental — ddr_set_t, 2T enforced) ")
            tgrid = Gtk.Grid(column_spacing=10, row_spacing=6, margin=8)
            tframe.add(tgrid)

            tgrid.attach(Gtk.Label(label="Timing Bin (>= CL18):", xalign=0), 0, 0, 1, 1)
            self.combo_timing_bin = Gtk.ComboBoxText()
            for opt in hw.DDR_TIMING_BIN_OPTIONS:
                self.combo_timing_bin.append(str(opt), hw.DDR_TIMING_BIN_LABELS[opt])
            self.combo_timing_bin.set_active_id("0")
            self.combo_timing_bin.connect("changed", self._on_timing_bin_changed)
            tgrid.attach(self.combo_timing_bin, 1, 0, 1, 1)

            self.lbl_timing_bin_info = Gtk.Label(
                label=hw.format_timing_bin_readout(0, 1320),
                xalign=0,
                wrap=True,
                selectable=True,
            )
            self.lbl_timing_bin_info.get_style_context().add_class("mono")
            self.lbl_timing_bin_info.get_style_context().add_class("info-box")
            tgrid.attach(self.lbl_timing_bin_info, 0, 1, 2, 1)

            tgrid.attach(Gtk.Label(label="tRFC Strap (ddr_rfc_type):", xalign=0), 0, 2, 1, 1)
            self.combo_rfc_type = Gtk.ComboBoxText()
            for k, lbl in sorted(hw.DDR_RFC_TYPE_LABELS.items()):
                self.combo_rfc_type.append(str(k), f"{k} — {lbl}")
            self.combo_rfc_type.set_active_id("8")
            tgrid.attach(self.combo_rfc_type, 1, 2, 1, 1)

            tbtn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.btn_dram_flash_tim = Gtk.Button(label="Flash BL2 Timing Straps (reboot required)")
            self.btn_dram_flash_tim.get_style_context().add_class("destructive-action")
            self.btn_dram_flash_tim.set_sensitive(False)
            self.btn_dram_flash_tim.connect("clicked", self._on_flash_dram_timings)
            self.btn_dram_rev_tim = Gtk.Button(label="Revert Timing Straps to Stock")
            self.btn_dram_rev_tim.set_sensitive(not ram_oc_disabled)
            self.btn_dram_rev_tim.connect("clicked", self._on_revert_dram_timings)
            tbtn_row.pack_start(self.btn_dram_flash_tim, True, True, 0)
            tbtn_row.pack_start(self.btn_dram_rev_tim, False, False, 0)
            tgrid.attach(tbtn_row, 0, 3, 2, 1)

            box.pack_start(tframe, False, False, 0)
            return scroll

        # --- Tab 5: Integrated Stress Tests ---
        def _build_stress_tab(self):
            inner_nb = Gtk.Notebook()
            self.stress_notebook = inner_nb
            self.stress_mlucas_idx = inner_nb.append_page(
                self._build_mlucas_subtab(),
                Gtk.Label(label="CPU / RAM — Mlucas (Prime95 ARM64)"),
            )
            self.stress_gpu_idx = inner_nb.append_page(
                self._build_gpu_stress_subtab(),
                Gtk.Label(label="GPU — 3D Load & Artifact Test"),
            )
            return inner_nb

        def _open_stress_test(self, which="mlucas", mlucas_profile=None):
            self.notebook.set_current_page(self.stress_page_idx)
            if which == "gpu":
                self.stress_notebook.set_current_page(self.stress_gpu_idx)
            else:
                self.stress_notebook.set_current_page(self.stress_mlucas_idx)
                if not self.mlucas_runner.running and mlucas_profile:
                    if mlucas_profile == "small":
                        self.rb_ml_small.set_active(True)
                    elif mlucas_profile == "large":
                        self.rb_ml_large.set_active(True)
                    elif mlucas_profile == "blend":
                        self.rb_ml_blend.set_active(True)

        def _build_mlucas_subtab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)

            # Top status row
            srow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            self.lbl_ml_elapsed = Gtk.Label(label="Elapsed: 00:00:00")
            self.lbl_ml_elapsed.get_style_context().add_class("mono")
            self.lbl_ml_passes = Gtk.Label(label="Passes: 0")
            self.lbl_ml_passes.get_style_context().add_class("mono")
            self.lbl_ml_err_badge = Gtk.Label(label="0 Errors")
            self.lbl_ml_err_badge.get_style_context().add_class("badge-ok")
            ml_path = self.mlucas_runner.mlucas_path
            lbl_bin = Gtk.Label(
                label=f"Engine: {ml_path or 'mlucas NOT found'}", xalign=0
            )
            lbl_bin.get_style_context().add_class("mono")
            lbl_bin.set_ellipsize(Pango.EllipsizeMode.START)
            srow.pack_start(lbl_bin, True, True, 0)
            srow.pack_start(self.lbl_ml_elapsed, False, False, 0)
            srow.pack_start(self.lbl_ml_passes, False, False, 0)
            srow.pack_start(self.lbl_ml_err_badge, False, False, 0)
            box.pack_start(srow, False, False, 0)

            # Controls
            ctrl = Gtk.Grid(column_spacing=16, row_spacing=4, margin=4)
            box.pack_start(ctrl, False, False, 0)

            m_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            self.rb_ml_small = Gtk.RadioButton.new_with_label(None, "Small FFTs (max FPU heat)")
            self.rb_ml_large = Gtk.RadioButton.new_with_label_from_widget(
                self.rb_ml_small, "In-place Large FFTs (RAM bus)"
            )
            self.rb_ml_blend = Gtk.RadioButton.new_with_label_from_widget(
                self.rb_ml_small, "Blend (CPU + cache + RAM)"
            )
            self.rb_ml_custom = Gtk.RadioButton.new_with_label_from_widget(
                self.rb_ml_small, "Custom FFT:"
            )
            self.rb_ml_small.set_active(True)
            m_box.pack_start(self.rb_ml_small, False, False, 0)
            m_box.pack_start(self.rb_ml_large, False, False, 0)
            m_box.pack_start(self.rb_ml_blend, False, False, 0)

            cust_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            cust_row.pack_start(self.rb_ml_custom, False, False, 0)
            self.combo_ml_fft = Gtk.ComboBoxText()
            for sz in ms.VERIFIED_CUSTOM_FFTS:
                self.combo_ml_fft.append(str(sz), f"{sz}K")
            self.combo_ml_fft.set_active_id("64")
            self.combo_ml_fft.set_sensitive(False)
            cust_row.pack_start(self.combo_ml_fft, False, False, 0)
            self.combo_ml_iters = Gtk.ComboBoxText()
            for it in ms.VALID_ITERS:
                self.combo_ml_iters.append(str(it), f"{it}x")
            self.combo_ml_iters.set_active_id("1000")
            self.combo_ml_iters.set_sensitive(False)
            cust_row.pack_start(self.combo_ml_iters, False, False, 0)
            self.rb_ml_custom.connect(
                "toggled",
                lambda rb: (
                    self.combo_ml_fft.set_sensitive(rb.get_active()),
                    self.combo_ml_iters.set_sensitive(rb.get_active()),
                ),
            )
            m_box.pack_start(cust_row, False, False, 0)
            ctrl.attach(m_box, 0, 0, 1, 1)

            all_c = ms.select_target_cpus("all")
            big_c = ms.select_target_cpus("big")
            lit_c = ms.select_target_cpus("little")
            c_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            self.rb_ml_all = Gtk.RadioButton.new_with_label(None, f"All Cores ({len(all_c)})")
            self.rb_ml_big = Gtk.RadioButton.new_with_label_from_widget(
                self.rb_ml_all, f"Big Only ({len(big_c)})"
            )
            self.rb_ml_lit = Gtk.RadioButton.new_with_label_from_widget(
                self.rb_ml_all, f"LITTLE Only ({len(lit_c)})"
            )
            cnt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            self.rb_ml_cnt = Gtk.RadioButton.new_with_label_from_widget(
                self.rb_ml_all, "Threads:"
            )
            self.spin_ml_threads = Gtk.SpinButton.new_with_range(1, max(1, len(all_c)), 1)
            self.spin_ml_threads.set_value(len(all_c))
            self.spin_ml_threads.set_sensitive(False)
            self.rb_ml_cnt.connect(
                "toggled", lambda rb: self.spin_ml_threads.set_sensitive(rb.get_active())
            )
            cnt_row.pack_start(self.rb_ml_cnt, False, False, 0)
            cnt_row.pack_start(self.spin_ml_threads, False, False, 0)
            c_box.pack_start(self.rb_ml_all, False, False, 0)
            c_box.pack_start(self.rb_ml_big, False, False, 0)
            c_box.pack_start(self.rb_ml_lit, False, False, 0)
            c_box.pack_start(cnt_row, False, False, 0)
            ctrl.attach(c_box, 1, 0, 1, 1)

            a_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            t_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            t_row.pack_start(Gtk.Label(label="Cutoff (°C):"), False, False, 0)
            self.spin_ml_cutoff = Gtk.SpinButton.new_with_range(65, 95, 1)
            self.spin_ml_cutoff.set_value(85)
            t_row.pack_start(self.spin_ml_cutoff, False, False, 0)
            a_box.pack_start(t_row, False, False, 0)

            self.chk_ml_stop_err = Gtk.CheckButton(label="Stop on first error")
            a_box.pack_start(self.chk_ml_stop_err, False, False, 0)

            p_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            p_row.pack_start(Gtk.Label(label="Priority:"), False, False, 0)
            self.combo_ml_prio = Gtk.ComboBoxText()
            self.combo_ml_prio.append("0", "Normal (nice 0)")
            self.combo_ml_prio.append("-10", "High (nice -10)")
            self.combo_ml_prio.append("10", "Low (nice +10)")
            self.combo_ml_prio.set_active_id("0")
            p_row.pack_start(self.combo_ml_prio, True, True, 0)
            a_box.pack_start(p_row, False, False, 0)

            b_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            self.btn_ml_start = Gtk.Button(label="Start Mlucas")
            self.btn_ml_start.get_style_context().add_class("suggested-action")
            self.btn_ml_start.set_sensitive(bool(ml_path))
            self.btn_ml_start.connect("clicked", self._on_mlucas_start)
            self.btn_ml_stop = Gtk.Button(label="Stop")
            self.btn_ml_stop.get_style_context().add_class("destructive-action")
            self.btn_ml_stop.set_sensitive(False)
            self.btn_ml_stop.connect("clicked", lambda *_: self.mlucas_runner.stop("Stopped by user"))
            btn_clr = Gtk.Button(label="Clear")
            btn_clr.connect("clicked", lambda *_: self.ml_log_buf.set_text(""))
            b_row.pack_start(self.btn_ml_start, True, True, 0)
            b_row.pack_start(self.btn_ml_stop, False, False, 0)
            b_row.pack_start(btn_clr, False, False, 0)
            a_box.pack_start(b_row, False, False, 0)
            ctrl.attach(a_box, 2, 0, 1, 1)

            paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
            paned.set_position(145)
            box.pack_start(paned, True, True, 0)

            self.ml_store = Gtk.ListStore(int, str, str, str, str, str, str, str, str, str)
            tree = Gtk.TreeView(model=self.ml_store)
            for title, cid, wmin in [
                ("Worker", 1, 70),
                ("CPU", 2, 42),
                ("Cluster", 3, 125),
                ("State", 4, 110),
                ("Test", 5, 95),
                ("Passes", 6, 55),
                ("Errors", 7, 50),
                ("MaxErr", 8, 60),
                ("Last Event", 9, 200),
            ]:
                ren = Gtk.CellRendererText()
                col = Gtk.TreeViewColumn(title, ren, text=cid)
                col.set_resizable(True)
                col.set_min_width(wmin)
                tree.append_column(col)
            ts = Gtk.ScrolledWindow()
            ts.add(tree)
            paned.pack1(ts, True, False)

            self.ml_log_view = Gtk.TextView()
            self.ml_log_view.set_editable(False)
            self.ml_log_view.set_cursor_visible(False)
            self.ml_log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.ml_log_view.get_style_context().add_class("mono")
            self.ml_log_buf = self.ml_log_view.get_buffer()
            self.ml_log_scroll = Gtk.ScrolledWindow()
            self.ml_log_scroll.add(self.ml_log_view)
            paned.pack2(self.ml_log_scroll, True, False)

            return box

        def _build_gpu_stress_subtab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, margin=10)

            # Left: 256x256 live preview
            prev_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            prev_box = Gtk.Box()
            prev_box.get_style_context().add_class("preview-frame")
            self.img_gpu_preview = Gtk.Image()
            self.img_gpu_preview.set_size_request(gs.PREVIEW_WIDTH, gs.PREVIEW_HEIGHT)
            prev_box.pack_start(self.img_gpu_preview, True, True, 0)
            prev_frame.pack_start(prev_box, False, False, 0)
            lbl_pnote = Gtk.Label(label="Live 256x256 3D raymarch preview\n(Panfrost / GLES2 offscreen FBO)")
            lbl_pnote.set_justify(Gtk.Justification.CENTER)
            lbl_pnote.get_style_context().add_class("mono")
            prev_frame.pack_start(lbl_pnote, False, False, 0)
            box.pack_start(prev_frame, False, False, 0)

            # Right: controls, stats, log
            right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.pack_start(right, True, True, 0)

            crow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            crow.pack_start(Gtk.Label(label="Preset:"), False, False, 0)
            self.combo_gstress_preset = Gtk.ComboBoxText()
            for key, pinfo in gs.GPU_STRESS_PRESETS.items():
                self.combo_gstress_preset.append(key, pinfo["label"])
            self.combo_gstress_preset.set_active_id("heavy")
            crow.pack_start(self.combo_gstress_preset, True, True, 0)
            crow.pack_start(Gtk.Label(label="Cutoff (°C):"), False, False, 0)
            self.spin_gstress_cutoff = Gtk.SpinButton.new_with_range(65, 95, 1)
            self.spin_gstress_cutoff.set_value(85)
            crow.pack_start(self.spin_gstress_cutoff, False, False, 0)
            right.pack_start(crow, False, False, 0)

            brow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.btn_gs_start = Gtk.Button(label="Start 3D GPU Stress Test")
            self.btn_gs_start.get_style_context().add_class("suggested-action")
            self.btn_gs_start.connect("clicked", self._on_gpu_stress_start)
            self.btn_gs_stop = Gtk.Button(label="Stop")
            self.btn_gs_stop.get_style_context().add_class("destructive-action")
            self.btn_gs_stop.set_sensitive(False)
            self.btn_gs_stop.connect(
                "clicked",
                lambda *_: self.gpu_runner and self.gpu_runner.stop("Stopped by user"),
            )
            brow.pack_start(self.btn_gs_start, False, False, 0)
            brow.pack_start(self.btn_gs_stop, False, False, 0)
            lbl_esc = Gtk.Label(label="(or hold Esc)")
            lbl_esc.get_style_context().add_class("mono")
            brow.pack_start(lbl_esc, False, False, 0)
            self.lbl_gs_badge = Gtk.Label(label="0 Errors")
            self.lbl_gs_badge.get_style_context().add_class("badge-ok")
            brow.pack_end(self.lbl_gs_badge, False, False, 0)
            right.pack_start(brow, False, False, 0)

            self.lbl_gs_stats = Gtk.Label(
                label=(
                    "State    : IDLE\n"
                    "Renderer : -\n"
                    "FPS      : 0.0   | Frames: 0   | Verified Passes: 0\n"
                    "GPU MHz  : -     | CPU Temp: - | Elapsed: 00:00:00"
                ),
                xalign=0,
                selectable=True,
            )
            self.lbl_gs_stats.get_style_context().add_class("mono")
            right.pack_start(self.lbl_gs_stats, False, False, 0)

            lframe = Gtk.Frame(label=" 3D GPU Test Log ")
            self.gs_log_view = Gtk.TextView()
            self.gs_log_view.set_editable(False)
            self.gs_log_view.set_cursor_visible(False)
            self.gs_log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.gs_log_view.get_style_context().add_class("mono")
            self.gs_log_buf = self.gs_log_view.get_buffer()
            self.gs_log_scroll = Gtk.ScrolledWindow()
            self.gs_log_scroll.add(self.gs_log_view)
            lframe.add(self.gs_log_scroll)
            right.pack_start(lframe, True, True, 0)

            return box

        # --- Tab 6: System & Safety ---
        def _build_system_tab(self):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=10)

            self.lbl_sys_status = Gtk.Label(xalign=0)
            self.lbl_sys_status.get_style_context().add_class("mono")
            box.pack_start(self.lbl_sys_status, False, False, 0)

            grid = Gtk.Grid(column_spacing=10, row_spacing=10)
            b_persist = Gtk.Button(label="Persist Current CPU & GPU Settings Across Reboots")
            b_persist.get_style_context().add_class("suggested-action")
            b_persist.connect("clicked", self._on_persist_enable)
            grid.attach(b_persist, 0, 0, 1, 1)

            b_unpersist = Gtk.Button(label="Remove Reboot Persistence")
            b_unpersist.connect(
                "clicked",
                lambda *_: self._run_helper_action(
                    ["persist-disable"], "Remove Reboot Persistence"
                ),
            )
            grid.attach(b_unpersist, 1, 0, 1, 1)

            b_revert = Gtk.Button(label="Full Revert Everything to Stock")
            b_revert.get_style_context().add_class("destructive-action")
            b_revert.connect("clicked", self._on_full_revert)
            grid.attach(b_revert, 0, 1, 1, 1)

            b_stress = Gtk.Button(label="Open Integrated Stress Tests (Mlucas / 3D GPU)")
            b_stress.connect(
                "clicked", lambda *_: self.notebook.set_current_page(self.stress_page_idx)
            )
            grid.attach(b_stress, 1, 1, 1, 1)

            box.pack_start(grid, False, False, 0)

            note = Gtk.Label(xalign=0, wrap=True)
            note.set_markup(
                "<i>Tip: Enabling persistence disables any legacy <b>odroid-n2-oc.service</b> automatically. "
                "Onboard SPI flash is never written — BL2 operations only target the MMC/SD card holding '/'.</i>"
            )
            box.pack_start(note, False, False, 0)

            return box

        # --- Tab 7: About & Credits ---
        def _build_about_tab(self):
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=12)
            scroll.add(box)

            head = Gtk.Label(xalign=0, wrap=True)
            head.set_markup(
                f"<span size='x-large'><b>{APP_NAME} v{VERSION}</b></span>\n"
                "Native Debian / Ubuntu / Armbian monitoring, overclocking, and stability-testing suite "
                "for <b>ODROID S922X / G12B</b> boards.\n"
                f"License: <a href=\"{GLib.markup_escape_text(LICENSE_URL)}\">{GLib.markup_escape_text(LICENSE)} License</a> "
                "(source code &amp; docs; third-party tools and stock BL2 recovery binary retain their own licenses)"
            )
            head.connect("activate-link", self._on_activate_link)
            box.pack_start(head, False, False, 0)

            caps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            caps_box.get_style_context().add_class("info-box")
            lcaps = Gtk.Label(xalign=0, wrap=True)
            lcaps.set_markup(
                "<b>Supported Hardware Caps:</b>\n"
                "• <b>ODROID-N2</b>       : Big 2208 / LITTLE 2208 MHz @ 1022 mV | DDR4 | GPU 1000 MHz | RAM DDR4-3000\n"
                "• <b>ODROID-N2+</b>      : Big 2496 / LITTLE 2304 MHz @ 1040 mV | DDR4 | GPU 1000 MHz | RAM DDR4-3000\n"
                "• <b>ODROID-N2L</b>      : Big 2496 / LITTLE 2304 MHz @ 1040 mV | LPDDR4 (RAM OC disabled) | GPU 1000 MHz\n"
                "• <b>ODROID-GO Ultra</b> : Big 2496 / LITTLE 2304 MHz @ 1025 / 1012.5 mV | LPDDR4 (RAM OC disabled) | GPU 1000 MHz\n"
                "• <b>Safety</b>          : DDR4 is fixed at 1.2 V; LPDDR4 is fixed at 1.1 V. Onboard SPI flash is never written."
            )
            caps_box.pack_start(lcaps, False, False, 0)
            box.pack_start(caps_box, False, False, 0)

            lbl_cr = Gtk.Label(xalign=0)
            lbl_cr.set_markup("<b>Projects, Authors &amp; Clickable Sources (opens default browser)</b>")
            box.pack_start(lbl_cr, False, False, 0)

            for item in CREDITS:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                card.get_style_context().add_class("credit-card")
                links_markup = "  ·  ".join(
                    f'<a href="{GLib.markup_escape_text(url)}">{GLib.markup_escape_text(label)}</a>'
                    for label, url in item["links"]
                )
                lbl = Gtk.Label(xalign=0, wrap=True)
                lbl.set_markup(
                    f"<b>{GLib.markup_escape_text(item['name'])}</b>\n"
                    f"Authors: {GLib.markup_escape_text(item['authors'])}\n"
                    f"{GLib.markup_escape_text(item['role'])}\n"
                    f"{links_markup}"
                )
                lbl.connect("activate-link", self._on_activate_link)
                card.pack_start(lbl, False, False, 0)
                box.pack_start(card, False, False, 0)

            return scroll

        def _on_activate_link(self, _label, uri):
            try:
                Gtk.show_uri_on_window(self, uri, 0)
                return True
            except Exception:
                pass
            try:
                if shutil.which("xdg-open"):
                    subprocess.Popen(["xdg-open", uri], start_new_session=True)
                else:
                    webbrowser.open(uri)
                return True
            except Exception as exc:
                self._log(f"WARN: Could not open link {uri}: {exc}")
                return False

        # --- Telemetry Timer ---
        def _restart_timer(self):
            if self.timer_id is not None:
                GLib.source_remove(self.timer_id)
                self.timer_id = None
            if not self.paused:
                self.timer_id = GLib.timeout_add(self.interval_ms, self._tick)

        def _on_refresh_changed(self, combo):
            val = combo.get_active_id()
            if val and val.isdigit():
                self.interval_ms = int(val)
                self._restart_timer()

        def _on_pause_toggled(self, btn):
            self.paused = btn.get_active()
            btn.set_label("Resume Monitor" if self.paused else "Pause Monitor")
            if not self.paused:
                self.prev_stat = hw.read_proc_stat_cpus()
            self._restart_timer()

        def _on_reset_peaks(self, _btn):
            self.min_seen.clear()
            self.max_seen.clear()
            self.gpu_min_seen = None
            self.gpu_max_seen = None
            self._tick()

        def _set_temp_label(self, lbl, prefix, temp_c):
            ctx = lbl.get_style_context()
            for cls in ("temp-ok", "temp-warn", "temp-hot"):
                ctx.remove_class(cls)
            if temp_c is None:
                lbl.set_text(f"{prefix}: N/A")
                return
            lbl.set_text(f"{prefix}: {temp_c:.1f} °C")
            if temp_c >= 80:
                ctx.add_class("temp-hot")
            elif temp_c >= 70:
                ctx.add_class("temp-warn")
            else:
                ctx.add_class("temp-ok")

        def _tick(self):
            therms = hw.get_thermal_zones()
            self._set_temp_label(self.lbl_cpu_temp, "CPU", therms["cpu"])
            self._set_temp_label(self.lbl_ddr_temp, "DDR", therms["ddr"])

            volts = hw.get_vddcpu_voltages()
            self.lbl_volts.set_text("  ".join(f"{k}:{v}mV" for k, v in volts.items()))

            boost = hw.get_boost_state()
            bctx = self.lbl_boost.get_style_context()
            bctx.remove_class("boost-on")
            bctx.remove_class("boost-off")
            if boost == "1":
                self.lbl_boost.set_text("Boost: ON")
                bctx.add_class("boost-on")
            elif boost == "0":
                self.lbl_boost.set_text("Boost: OFF")
                bctx.add_class("boost-off")
            else:
                self.lbl_boost.set_text("Boost: N/A")

            curr_stat = hw.read_proc_stat_cpus()
            for c in self.cores:
                cid = c["id"]
                info = hw.read_core_freq_info(c["cpufreq_dir"])
                w = self.core_widgets[cid]
                cur = info["cur_mhz"]
                lo = info["min_mhz"]
                hi = info["max_mhz"]
                if cur is not None:
                    w["freq"].set_text(f"{cur:4d} MHz")
                    if cid not in self.min_seen or cur < self.min_seen[cid]:
                        self.min_seen[cid] = cur
                    if cid not in self.max_seen or cur > self.max_seen[cid]:
                        self.max_seen[cid] = cur
                    denom = hi - lo
                    frac = (cur - lo) / denom if denom > 0 else (1.0 if cur >= hi else 0.0)
                    w["pbar"].set_fraction(max(0.0, min(1.0, frac)))
                    cap_s = info["scale_max_mhz"] if info["scale_max_mhz"] else hi
                    w["pbar"].set_text(f"{cur} / {cap_s} MHz (HW max {hi})")
                else:
                    w["freq"].set_text("N/A")
                    w["pbar"].set_fraction(0.0)
                    w["pbar"].set_text("N/A")
                mn = self.min_seen.get(cid, "--")
                mx = self.max_seen.get(cid, "--")
                w["meta"].set_text(f"Min: {mn} MHz   Peak: {mx} MHz   Gov: {info['gov']}")
                load = hw.calc_load_pct(self.prev_stat.get(cid), curr_stat.get(cid))
                w["load"].set_text(f"{load:5.1f}%" if load is not None else "  N/A ")
            self.prev_stat = curr_stat

            gpu = hw.get_gpu_info()
            if gpu and gpu["cur_mhz"] is not None:
                cur = gpu["cur_mhz"]
                self.lbl_hdr_gpu.set_text(f"GPU: {cur} MHz")
                self.lbl_gpu_freq.set_text(f"{cur:4d} MHz")
                if self.gpu_min_seen is None or cur < self.gpu_min_seen:
                    self.gpu_min_seen = cur
                if self.gpu_max_seen is None or cur > self.gpu_max_seen:
                    self.gpu_max_seen = cur
                denom = gpu["hw_max_mhz"] - gpu["min_mhz"]
                frac = (cur - gpu["min_mhz"]) / denom if denom > 0 else 1.0
                self.gpu_pbar.set_fraction(max(0.0, min(1.0, frac)))
                self.gpu_pbar.set_text(f"{cur} / {gpu['max_mhz']} MHz (HW max {gpu['hw_max_mhz']})")
                self.lbl_gpu_meta.set_text(
                    f"Min: {self.gpu_min_seen} MHz   Peak: {self.gpu_max_seen} MHz   Gov: {gpu['gov']}"
                )
            else:
                self.lbl_hdr_gpu.set_text("GPU: N/A")
                self.lbl_gpu_freq.set_text("N/A")
                self.gpu_pbar.set_fraction(0.0)
                self.gpu_pbar.set_text("N/A")
                self.lbl_gpu_meta.set_text("GPU devfreq unavailable")

            if self.mlucas_runner.running and self.mlucas_runner.start_time is not None:
                self.lbl_ml_elapsed.set_text(
                    f"Elapsed: {ms.format_elapsed(time.monotonic() - self.mlucas_runner.start_time)}"
                )

            return True

        def _refresh_config_tabs(self):
            ovs = hw.get_overlay_statuses(self.board)
            if ovs["cpu_installed"] and ovs["cpu_live"]:
                cpu_ov_txt = f"CPU Turbo Overlay : Installed & Loaded ({hw.CPU_OVERLAY_NAME})"
            elif ovs["cpu_installed"] and not ovs["cpu_live"]:
                cpu_ov_txt = f"CPU Turbo Overlay : Installed (reboot required to load {self.board['big_cap_mhz']}/{self.board['little_cap_mhz']} ladder)"
            elif ovs["cpu_legacy"]:
                cpu_ov_txt = f"CPU Turbo Overlay : Legacy overlay detected ({', '.join(ovs['cpu_legacy'])}) — click Install to upgrade"
            else:
                cpu_ov_txt = "CPU Turbo Overlay : Not installed"
            self.lbl_cpu_ov_status.set_text(cpu_ov_txt)

            for pol in hw.get_cpu_topology():
                pname = pol["policy"]
                w = self.cpu_ctrl_widgets.get(pname)
                if not w:
                    continue
                cap_khz = (
                    self.board["big_cap_mhz"] * 1000
                    if pol["tier"] == "big"
                    else self.board["little_cap_mhz"] * 1000
                )
                w["gov"].remove_all()
                for g in pol["available_governors"]:
                    w["gov"].append(g, g)
                w["gov"].set_active_id(pol["gov"])

                boost_set = set(pol["boost_khz"])
                all_khz = sorted({k for k in (pol["available_khz"] + pol["boost_khz"]) if k <= cap_khz})
                w["min"].remove_all()
                w["max"].remove_all()
                for k in all_khz:
                    mhz = round(k / 1000.0)
                    tag = " [boost]" if k in boost_set else ""
                    w["min"].append(str(k), f"{mhz} MHz{tag}")
                    w["max"].append(str(k), f"{mhz} MHz{tag}")
                if pol["min_khz"] is not None:
                    w["min"].set_active_id(str(pol["min_khz"]))
                if pol["max_khz"] is not None:
                    w["max"].set_active_id(str(pol["max_khz"]))

            if ovs["gpu_installed"] and ovs["gpu_live"]:
                gpu_ov_txt = f"GPU 1000 MHz Overlay : Installed & Loaded ({hw.GPU_OVERLAY_NAME})"
            elif ovs["gpu_installed"] and not ovs["gpu_live"]:
                gpu_ov_txt = "GPU 1000 MHz Overlay : Installed (reboot required to load)"
            else:
                gpu_ov_txt = "GPU 1000 MHz Overlay : Not installed"
            self.lbl_gpu_ov_status.set_text(gpu_ov_txt)

            gpu = hw.get_gpu_info()
            self.combo_gpu_gov.remove_all()
            self.combo_gpu_max.remove_all()
            if gpu:
                for g in gpu["available_governors"]:
                    self.combo_gpu_gov.append(g, g)
                self.combo_gpu_gov.set_active_id(gpu["gov"])
                for hz in gpu["available_hz"]:
                    if hz <= hw.GPU_CAP_HZ:
                        self.combo_gpu_max.append(str(hz), f"{round(hz / 1e6)} MHz")
                self.combo_gpu_max.set_active_id(str(gpu["max_hz"]))

            pstat = hw.get_persistence_status()
            p_txt = (
                f"Enabled ({hw.SYSTEMD_SERVICE_NAME})"
                if pstat["enabled"]
                else ("Installed (disabled)" if pstat["installed"] else "Disabled")
            )
            leg_txt = (
                f"Legacy {hw.LEGACY_SYSTEMD_SERVICE_NAME} detected (auto-disabled when you enable persistence here)"
                if pstat["legacy_installed"]
                else "None"
            )
            self.lbl_sys_status.set_text(
                f"Board              : {self.board['label']} ({self.board['model']})\n"
                f"Active overlays    : {', '.join(ovs['env_overlays']) or '(none)'}\n"
                f"Reboot persistence : {p_txt}\n"
                f"Legacy service     : {leg_txt}"
            )

        # --- Startup Single-Auth Helper Daemon ---
        def _kickoff_startup_auth(self, force=False):
            if self.daemon.is_alive():
                if force:
                    self._on_read_dram_status(None)
                return False
            self.btn_admin.set_label("Admin: Authenticating...")
            self.btn_admin.set_sensitive(False)

            def _bg():
                ok, msg = self.daemon.start_auth()
                def _ui():
                    if ok:
                        self.btn_admin.set_label("Admin: Active")
                        self.btn_admin.set_sensitive(False)
                        self._log(f"Admin session active ({msg}) — no further prompts needed.")
                        self._on_read_dram_status(None)
                    else:
                        self.btn_admin.set_label("Admin: Read-only (Auth)")
                        self.btn_admin.set_sensitive(True)
                        self._log(f"Admin auth skipped/failed: {msg} (click 'Admin: Read-only' to authenticate once).")
                    return False
                GLib.idle_add(_ui)

            threading.Thread(target=_bg, daemon=True).start()
            return False

        def _invoke_helper(self, args):
            if not self.helper_path:
                return {"ok": False, "error": "n2-unleasher-helper not found."}
            if not self.daemon.is_alive():
                ok, msg = self.daemon.start_auth()
                if ok:
                    self.btn_admin.set_label("Admin: Active")
                    self.btn_admin.set_sensitive(False)
                    self._log(f"Admin session active ({msg}).")
                else:
                    return {"ok": False, "error": msg}
            return self.daemon.call(args)

        def _run_helper_action(self, args, label):
            self._log(f"Running: {label}...")
            res = self._invoke_helper(args)
            if res.get("ok"):
                self._log(f"OK: {res.get('message', 'OK')}")
                for w in res.get("warnings", []):
                    self._log(f"WARN: {w}")
                self._refresh_config_tabs()
            else:
                self._log(f"ERR: {res.get('error', 'Unknown error')}")
                self._show_error(label, res.get("error", "Unknown error"))
            return res

        def _confirm_with_timeout(self, title, body, revert_cb):
            remaining = [CONFIRM_TIMEOUT_S]
            dlg = Gtk.Dialog(title=title, transient_for=self, flags=0)
            dlg.add_button("Revert Now", Gtk.ResponseType.CANCEL)
            dlg.add_button("Keep Settings", Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.CANCEL)

            lbl = Gtk.Label(wrap=True, margin=12)
            dlg.get_content_area().add(lbl)

            def _update_lbl():
                lbl.set_markup(f"{body}\n\n<b>Auto-reverting in {remaining[0]} second(s)...</b>")

            _update_lbl()
            dlg.show_all()

            def _countdown():
                remaining[0] -= 1
                if remaining[0] <= 0:
                    dlg.response(Gtk.ResponseType.CANCEL)
                    return False
                _update_lbl()
                return True

            tid = GLib.timeout_add_seconds(1, _countdown)
            resp = dlg.run()
            GLib.source_remove(tid)
            dlg.destroy()

            if resp == Gtk.ResponseType.OK:
                self._log(f"Kept settings ({title}).")
            else:
                self._log(f"Reverting settings ({title})...")
                revert_cb()
                self._refresh_config_tabs()

        # --- CPU/GPU/RAM Actions ---
        def _apply_cpu_preset(self, preset):
            topo = hw.get_cpu_topology()
            pol_map = {}
            want_boost = 0
            for pol in topo:
                avail = pol["available_khz"]
                if not avail:
                    continue
                cap_khz = (
                    self.board["big_cap_mhz"]
                    if pol["tier"] == "big"
                    else self.board["little_cap_mhz"]
                ) * 1000
                if preset == "stock":
                    gov = "schedutil" if "schedutil" in pol["available_governors"] else pol["gov"]
                    pol_map[pol["policy"]] = {"gov": gov, "min_khz": avail[0], "max_khz": avail[-1]}
                    want_boost = 0
                elif preset == "dynamic_oc":
                    gov = "ondemand" if "ondemand" in pol["available_governors"] else pol["gov"]
                    all_khz = sorted({k for k in (avail + pol["boost_khz"]) if k <= cap_khz})
                    hi = all_khz[-1] if all_khz else avail[-1]
                    pol_map[pol["policy"]] = {"gov": gov, "min_khz": avail[0], "max_khz": hi}
                    if hi > avail[-1]:
                        want_boost = 1
                elif preset == "nonboost_perf":
                    gov = "performance" if "performance" in pol["available_governors"] else pol["gov"]
                    pol_map[pol["policy"]] = {"gov": gov, "min_khz": avail[0], "max_khz": avail[-1]}
                    want_boost = 0
            payload = {"policies": pol_map, "boost": want_boost}
            res = self._run_helper_action(["apply-cpu", json.dumps(payload)], f"Apply CPU preset '{preset}'")
            if res.get("ok") and res.get("previous"):
                self._confirm_with_timeout(
                    "Confirm CPU Preset",
                    f"Applied preset <b>{preset}</b>.",
                    lambda: self._invoke_helper(["apply-cpu", json.dumps(res["previous"])]),
                )

        def _on_apply_cpu(self, _btn):
            pol_map = {}
            for pname, w in self.cpu_ctrl_widgets.items():
                gov = w["gov"].get_active_id()
                mn = w["min"].get_active_id()
                mx = w["max"].get_active_id()
                pol_map[pname] = {
                    "gov": gov,
                    "min_khz": int(mn) if mn and mn.isdigit() else None,
                    "max_khz": int(mx) if mx and mx.isdigit() else None,
                }
            res = self._run_helper_action(
                ["apply-cpu", json.dumps({"policies": pol_map})], "Apply CPU Settings"
            )
            if res.get("ok") and res.get("previous"):
                self._confirm_with_timeout(
                    "Confirm CPU Settings",
                    "New CPU frequency / governor settings applied.",
                    lambda: self._invoke_helper(["apply-cpu", json.dumps(res["previous"])]),
                )

        def _on_disable_boost(self, _btn):
            pol_map = {}
            for pol in hw.get_cpu_topology():
                if pol["available_khz"]:
                    hi_nb = pol["available_khz"][-1]
                    pol_map[pol["policy"]] = {
                        "gov": pol["gov"],
                        "min_khz": min(pol["min_khz"] or hi_nb, hi_nb),
                        "max_khz": hi_nb,
                    }
            self._run_helper_action(
                ["apply-cpu", json.dumps({"policies": pol_map, "boost": 0})],
                "Disable Boost",
            )

        def _on_apply_gpu(self, _btn):
            gov = self.combo_gpu_gov.get_active_id()
            mx = self.combo_gpu_max.get_active_id()
            args = ["apply-gpu"]
            if gov:
                args += ["--gov", gov]
            if mx and mx.isdigit():
                args += ["--max-hz", mx]
            res = self._run_helper_action(args, "Apply GPU Settings")
            if res.get("ok") and res.get("previous"):
                prev = res["previous"]
                rev_args = ["apply-gpu"]
                if prev.get("gov"):
                    rev_args += ["--gov", str(prev["gov"])]
                if prev.get("max_hz") is not None:
                    rev_args += ["--max-hz", str(prev["max_hz"])]
                self._confirm_with_timeout(
                    "Confirm GPU Settings",
                    f"Applied GPU max <b>{round(int(mx or 0)/1e6)} MHz</b> (gov: {gov}).",
                    lambda: self._invoke_helper(rev_args),
                )

        def _on_timing_bin_changed(self, _widget=None):
            if not hasattr(self, "lbl_timing_bin_info"):
                return
            tbin_s = self.combo_timing_bin.get_active_id() or "0"
            dram_s = self.combo_dram.get_active_id() or str(self._active_dram_mhz)
            tbin = int(tbin_s) if tbin_s.isdigit() else 0
            dram_mhz = int(dram_s) if dram_s.isdigit() else self._active_dram_mhz
            self.lbl_timing_bin_info.set_text(hw.format_timing_bin_readout(tbin, dram_mhz))

        def _on_read_dram_status(self, _btn):
            res = self._invoke_helper(["status-root"])
            if not res.get("ok"):
                self._log(f"ERR reading DRAM status: {res.get('error')}")
                if _btn is not None:
                    self._show_error("DRAM Status", res.get("error", "Unknown error"))
                return
            self.dram_last_root_info = res
            pll = res.get("dram_pll") or {}
            tim = res.get("dram_timings") or {}
            bl2 = res.get("bl2") or {}

            ram_type = self.board.get("ram_type", "DDR4")
            if pll.get("mhz"):
                self._active_dram_mhz = round(pll["mhz"])
                self.lbl_hdr_ram.set_text(f"RAM: {pll['mhz']:.0f} MHz")
                pll_txt = f"{pll['mhz']:.1f} MHz ({ram_type}-{pll['mts']}) [{pll['raw']}]"
            else:
                self.lbl_hdr_ram.set_text("RAM: N/A")
                pll_txt = str(pll)

            if tim.get("readable") and tim.get("cycles"):
                cy = tim["cycles"]
                tim_txt = (
                    f"{tim['summary']} | tFAW={cy['tFAW']} tRRD={cy['tRRD_S']}/{cy['tRRD_L']} "
                    f"tWR={cy['tWR']} tWTR={cy['tWTR_S']}/{cy['tWTR_L']} tCCD={cy['tCCD_S']}/{cy['tCCD_L']} "
                    f"tREFI={cy['tREFI_100ns']}x100ns"
                )
            else:
                tim_txt = tim.get("summary") or str(tim)

            if bl2.get("dram_mhz"):
                bl2_clk = (
                    f"{bl2['dram_mhz']} MHz ({ram_type}-{bl2['dram_mhz'] * 2}) on {res.get('boot_dev')} "
                    f"| slots={[hex(x) for x in bl2['slots']]} | @AML SHA OK"
                )
                bl2_straps = (
                    f"cmd_rate={bl2['cmd_rate']} (fixed 2T) | rfc_type={bl2['ddr_rfc_type']} ({bl2['ddr_rfc_label']}) "
                    f"| timing_bin={bl2['max_core_timing_freq'] or 'Auto'}"
                )
                el = bl2.get("electrical") or {}
                bl2_elec = (
                    f"clk_drv={el.get('clk_drv_ohm')}Ω dram_drv={el.get('dram_data_drv_ohm')}Ω "
                    f"dram_odt={el.get('dram_data_odt_ohm')}Ω soc_odt={el.get('soc_data_odt_ohm_p')}Ω "
                    f"vref(out/rx/dram)={el.get('vref_output_permil')}/{el.get('vref_receiver_permil')}/{el.get('vref_dram_permil')}‰"
                )
                self.combo_dram.set_active_id(str(bl2["dram_mhz"]))
                if str(bl2["max_core_timing_freq"]) in ("0", "1320", "1466", "1600"):
                    self.combo_timing_bin.set_active_id(str(bl2["max_core_timing_freq"]))
                if str(bl2["ddr_rfc_type"]) in ("7", "8"):
                    self.combo_rfc_type.set_active_id(str(bl2["ddr_rfc_type"]))
                self._on_timing_bin_changed()
            else:
                bl2_clk = str(bl2)
                bl2_straps = "-"
                bl2_elec = "-"

            self.lbl_dram_status.set_text(
                f"Live DRAM PLL : {pll_txt}\n"
                f"DMC Timings   : {tim_txt}\n"
                f"BL2 Clock     : {bl2_clk}\n"
                f"BL2 Straps    : {bl2_straps}\n"
                f"BL2 Electric  : {bl2_elec}\n"
                f"Stock Backup  : {res.get('bl2_backup') or 'Not saved yet (created on backup / first patch)'}"
            )
            self._update_dram_oc_lock_ui(res.get("bl2_backup_confirmed"))
            self._log(f"DRAM PLL: {pll_txt} | DMC: {tim_txt}")

        def _update_dram_oc_lock_ui(self, unlock_info):
            if getattr(self, "_ram_oc_disabled", False):
                return
            unlocked = bool(unlock_info)
            self._dram_oc_unlocked = unlocked
            if hasattr(self, "btn_dram_flash"):
                self.btn_dram_flash.set_sensitive(unlocked)
            if hasattr(self, "btn_dram_flash_tim"):
                self.btn_dram_flash_tim.set_sensitive(unlocked)
            if self.dram_lock_box is None or self.lbl_dram_lock is None:
                return
            ctx = self.dram_lock_box.get_style_context()
            ctx.remove_class("warn-box")
            ctx.remove_class("info-box")
            if unlocked:
                ctx.add_class("info-box")
                exp_path = unlock_info.get("exported_path")
                sha = (unlock_info.get("sha256") or "")[:16]
                if exp_path:
                    detail = f"Saved backup: <b>{GLib.markup_escape_text(exp_path)}</b>" + (
                        f" (SHA-256 <code>{sha}...</code>)" if sha else ""
                    )
                else:
                    detail = "Confirmed external off-device BL2 backup."
                self.lbl_dram_lock.set_markup(
                    "<b>RAM Overclocking UNLOCKED</b>\n"
                    f"{detail}\n"
                    "Keep a copy of your stock BL2 <b>off this SD card</b> so "
                    "<b>restore-bl2-sd.ps1</b> can restore it if needed."
                )
            else:
                ctx.add_class("warn-box")
                self.lbl_dram_lock.set_markup(
                    "<b>Step 1 — Back Up Your Stock BL2 to Unlock RAM Overclocking (LOCKED)</b>\n"
                    "Save a verified 64 KB copy of this board's stock BL2 to a safe location "
                    "(then copy it <b>off the SD card</b> to a USB drive, PC, or network share so "
                    "<b>restore-bl2-sd.ps1</b> can restore it if the board fails to boot)."
                )

        def _on_backup_dram_bl2(self, _btn):
            dlg = Gtk.FileChooserDialog(
                title="Save Stock BL2 Backup (64 KB)",
                parent=self,
                action=Gtk.FileChooserAction.SAVE,
            )
            dlg.add_buttons(
                Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                Gtk.STOCK_SAVE, Gtk.ResponseType.OK,
            )
            dlg.set_do_overwrite_confirmation(True)
            dlg.set_current_folder(os.path.expanduser("~"))
            dlg.set_current_name(f"bl2-{self.board.get('id', 'odroid')}-stock.bin")
            resp = dlg.run()
            dest = dlg.get_filename()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK or not dest:
                return
            res = self._run_helper_action(
                ["dram-backup", dest, "--uid", str(os.getuid()), "--gid", str(os.getgid())],
                "Backup Stock BL2",
            )
            if res.get("ok"):
                self._update_dram_oc_lock_ui(res.get("unlock_info") or {"exported_path": res.get("path"), "sha256": res.get("sha256")})
                info_dlg = Gtk.MessageDialog(
                    transient_for=self,
                    flags=0,
                    message_type=Gtk.MessageType.INFO,
                    buttons=Gtk.ButtonsType.OK,
                    text="Stock BL2 Backup Saved — RAM OC Unlocked",
                )
                info_dlg.format_secondary_text(
                    f"Saved verified 64 KB BL2 backup to:\n{res.get('path')}\n"
                    f"SHA-256: {res.get('sha256')}\n\n"
                    "IMPORTANT: Copy this file OFF the SD card (to a USB drive, PC, or network "
                    "share) so you can pass it to recovery\\restore-bl2-sd.ps1 on Windows if a "
                    "DRAM change prevents boot."
                )
                info_dlg.run()
                info_dlg.destroy()
                self._on_read_dram_status(None)

        def _on_unlock_dram_external(self, _btn):
            if not self._ask_yes_no(
                "Confirm External BL2 Backup",
                "Only unlock without saving a backup here if you already have a verified 64 KB "
                "stock BL2 backup for <b>this exact board and U-Boot/FIP image</b> stored safely "
                "off this SD card (for example, created with <b>restore-bl2-sd.ps1 -BackupOnly</b>).\n\n"
                "Unlock RAM overclocking now?",
            ):
                return
            res = self._run_helper_action(["dram-unlock"], "Unlock RAM OC (external backup)")
            if res.get("ok"):
                self._update_dram_oc_lock_ui(res.get("unlock_info") or {"exported_path": None})
                self._on_read_dram_status(None)

        def _confirm_typed_yes(self, title, markup_body, ok_label="Confirm"):
            dlg = Gtk.Dialog(title=title, transient_for=self, flags=0)
            dlg.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dlg.add_button(ok_label, Gtk.ResponseType.OK)
            box = dlg.get_content_area()
            box.set_spacing(8)
            box.set_border_width(12)
            lbl = Gtk.Label(wrap=True)
            lbl.set_markup(markup_body)
            entry = Gtk.Entry()
            box.add(lbl)
            box.add(entry)
            dlg.show_all()
            resp = dlg.run()
            typed = entry.get_text().strip()
            dlg.destroy()
            return resp == Gtk.ResponseType.OK and typed == "YES"

        def _on_flash_dram(self, _btn):
            mhz_s = self.combo_dram.get_active_id()
            if not mhz_s or not mhz_s.isdigit():
                return
            mhz = int(mhz_s)
            if not self._confirm_typed_yes(
                f"Confirm BL2 DRAM Flash ({mhz} MHz)",
                f"<b>Flash BL2 sectors 1..128 to {mhz} MHz (DDR4-{mhz * 2})?</b>\n\n"
                "MBR sector 0 &amp; SPI flash are NOT touched; SHA-256 readback is verified.\n"
                "Type <b>YES</b> below to confirm:",
                ok_label="Flash BL2",
            ):
                self._log("DRAM flash cancelled.")
                return
            res = self._run_helper_action(["dram-set", str(mhz)], f"Flash DRAM BL2 {mhz} MHz")
            if res.get("ok"):
                self._on_read_dram_status(None)

        def _on_flash_dram_timings(self, _btn):
            tbin = self.combo_timing_bin.get_active_id() or "0"
            rfc = self.combo_rfc_type.get_active_id() or "8"
            if not self._confirm_typed_yes(
                "Confirm BL2 Timing Straps",
                f"<b>Flash BL2 timing straps (sectors 1..128, 2T enforced)?</b>\n"
                f"• Timing Bin : {hw.DDR_TIMING_BIN_LABELS.get(int(tbin), tbin)}\n"
                f"• tRFC Strap : {rfc} ({hw.DDR_RFC_TYPE_LABELS.get(int(rfc), '')})\n\n"
                "Type <b>YES</b> below to confirm:",
                ok_label="Flash Straps",
            ):
                self._log("DRAM timing strap flash cancelled.")
                return
            res = self._run_helper_action(
                ["dram-timings", "--timing-bin", tbin, "--rfc", rfc],
                "Flash BL2 Timing Straps",
            )
            if res.get("ok"):
                self._on_read_dram_status(None)

        def _on_revert_dram_timings(self, _btn):
            if not self._ask_yes_no(
                "Revert Timing Straps to Stock",
                "Restore this board's original factory timing straps from its saved stock BL2 backup "
                "while keeping your current DRAM frequency? (Reboot required afterward.)",
            ):
                return
            res = self._run_helper_action(["dram-timings-revert"], "Revert BL2 Timing Straps")
            if res.get("ok"):
                self._on_read_dram_status(None)

        def _on_restore_dram(self, _btn):
            if not self._ask_yes_no(
                "Restore Stock DRAM BL2",
                "Restore stock BL2 to sectors 1..128 on the boot device? (Reboot required afterward.)",
            ):
                return
            res = self._run_helper_action(["dram-restore"], "Restore Stock BL2")
            if res.get("ok"):
                self._on_read_dram_status(None)

        # --- Mlucas Integrated Callbacks ---
        def _append_textview(self, text_buf, scroll, line):
            end = text_buf.get_end_iter()
            text_buf.insert(end, line.rstrip("\n") + "\n")
            if text_buf.get_line_count() > 2000:
                text_buf.delete(text_buf.get_start_iter(), text_buf.get_iter_at_line(400))
            adj = scroll.get_vadjustment()
            if adj is not None:
                GLib.idle_add(lambda: adj.set_value(adj.get_upper()) or False)

        def _on_mlucas_start(self, _btn):
            if self.rb_ml_small.get_active():
                mode_name, steps = "Small FFTs", list(ms.PROFILES["small"]["steps"])
            elif self.rb_ml_large.get_active():
                mode_name, steps = "In-place Large FFTs", list(ms.PROFILES["large"]["steps"])
            elif self.rb_ml_blend.get_active():
                mode_name, steps = "Blend", list(ms.PROFILES["blend"]["steps"])
            else:
                fk = int(self.combo_ml_fft.get_active_id() or "64")
                it = int(self.combo_ml_iters.get_active_id() or "1000")
                mode_name, steps = f"Custom ({fk}K x {it})", [(fk, it)]

            if self.rb_ml_big.get_active():
                cpus = ms.select_target_cpus("big")
            elif self.rb_ml_lit.get_active():
                cpus = ms.select_target_cpus("little")
            elif self.rb_ml_cnt.get_active():
                cpus = ms.select_target_cpus(thread_count=int(self.spin_ml_threads.get_value()))
            else:
                cpus = ms.select_target_cpus("all")

            self.ml_store.clear()
            self.mlucas_iters.clear()
            self._set_ml_err_badge(0)
            self.lbl_ml_passes.set_text("Passes: 0")
            self.btn_ml_start.set_sensitive(False)
            self.btn_ml_stop.set_sensitive(True)

            ok, msg = self.mlucas_runner.start(
                steps=steps,
                cpus=cpus,
                mode_name=mode_name,
                target_nice=int(self.combo_ml_prio.get_active_id() or "0"),
                thermal_cutoff_c=float(self.spin_ml_cutoff.get_value()),
                stop_on_error=self.chk_ml_stop_err.get_active(),
                allow_pkexec_renice=True,
                renice_callback=(
                    (lambda pid, nv: self.daemon.call(["renice", str(pid), str(nv)]))
                    if self.daemon.is_alive()
                    else None
                ),
            )
            if not ok:
                self._show_error("Mlucas Start Failed", msg)
                self.btn_ml_start.set_sensitive(bool(self.mlucas_runner.mlucas_path))
                self.btn_ml_stop.set_sensitive(False)

        def _set_ml_err_badge(self, errs):
            ctx = self.lbl_ml_err_badge.get_style_context()
            ctx.remove_class("badge-ok")
            ctx.remove_class("badge-err")
            if errs > 0:
                self.lbl_ml_err_badge.set_text(f"{errs} ERROR{'S' if errs != 1 else ''}!")
                ctx.add_class("badge-err")
            else:
                self.lbl_ml_err_badge.set_text("0 Errors")
                ctx.add_class("badge-ok")

        def _on_mlucas_worker_update(self, w):
            def _ui():
                it = self.mlucas_iters.get(w.idx)
                row = [
                    w.idx, f"Worker #{w.idx}", str(w.cpu_id), w.cluster_label,
                    w.state, w.current_test, str(w.passes), str(w.errors),
                    w.max_err, w.last_line[:120],
                ]
                if it is None:
                    self.mlucas_iters[w.idx] = self.ml_store.append(row)
                else:
                    for col_i, val in enumerate(row):
                        self.ml_store.set_value(it, col_i, val)
                self.lbl_ml_passes.set_text(f"Passes: {self.mlucas_runner.total_passes}")
                self._set_ml_err_badge(self.mlucas_runner.total_errors)
                return False

            GLib.idle_add(_ui)

        def _on_mlucas_worker_log(self, w, line):
            GLib.idle_add(
                lambda: self._append_textview(
                    self.ml_log_buf, self.ml_log_scroll, f"[W{w.idx}/CPU{w.cpu_id}] {line}"
                ) or False
            )

        def _on_mlucas_summary_log(self, msg):
            ts = datetime.now().strftime("%H:%M:%S")
            GLib.idle_add(
                lambda: self._append_textview(
                    self.ml_log_buf, self.ml_log_scroll, f"[{ts}] {msg}"
                ) or False
            )

        def _on_mlucas_error(self, w, reason):
            GLib.idle_add(
                lambda: self._log(f"MLUCAS ERROR CPU {w.cpu_id}: {reason}") or False
            )

        def _on_mlucas_done(self, reason, passes, errors):
            def _ui():
                self.btn_ml_start.set_sensitive(bool(self.mlucas_runner.mlucas_path))
                self.btn_ml_stop.set_sensitive(False)
                self._set_ml_err_badge(errors)
                self._log(f"Mlucas finished ({reason}): passes={passes}, errors={errors}")
                return False

            GLib.idle_add(_ui)

        # --- GPU 3D Stress Callbacks ---
        def _on_window_key_press(self, _widget, event):
            if event.keyval == Gdk.KEY_Escape and self.gpu_runner and self.gpu_runner.running:
                self.gpu_runner.stop("Stopped by user (Esc key)")
                return True
            return False

        def _on_gpu_stress_start(self, _btn):
            if self.gpu_runner and self.gpu_runner.running:
                return
            preset = self.combo_gstress_preset.get_active_id() or "heavy"
            cutoff = float(self.spin_gstress_cutoff.get_value())
            self.gs_log_buf.set_text("")
            self.btn_gs_start.set_sensitive(False)
            self.btn_gs_stop.set_sensitive(True)
            self._set_gs_badge(0)

            self.gpu_runner = gs.GpuStressRunner(
                preset=preset,
                thermal_cutoff_c=cutoff,
                enable_preview=True,
                on_stats=self._on_gpu_stress_stats,
                on_log=self._on_gpu_stress_log,
                on_preview_frame=self._on_gpu_preview_frame,
                on_done=self._on_gpu_stress_done,
            )
            self.gpu_runner.start()

        def _set_gs_badge(self, errs):
            ctx = self.lbl_gs_badge.get_style_context()
            ctx.remove_class("badge-ok")
            ctx.remove_class("badge-err")
            if errs > 0:
                self.lbl_gs_badge.set_text(f"{errs} ERROR{'S' if errs != 1 else ''}!")
                ctx.add_class("badge-err")
            else:
                self.lbl_gs_badge.set_text("0 Errors")
                ctx.add_class("badge-ok")

        def _on_gpu_preview_frame(self, rgba_bytes, w, h):
            if self._preview_pending:
                return
            self._preview_pending = True

            def _ui():
                try:
                    gb = GLib.Bytes.new(rgba_bytes)
                    pb = GdkPixbuf.Pixbuf.new_from_bytes(
                        gb, GdkPixbuf.Colorspace.RGB, True, 8, w, h, w * 4
                    )
                    self.img_gpu_preview.set_from_pixbuf(pb)
                finally:
                    self._preview_pending = False
                return False

            GLib.idle_add(_ui)

        def _on_gpu_stress_stats(self, st):
            def _ui():
                gmhz = f"{st['gpu_mhz']} MHz" if st.get("gpu_mhz") is not None else "-"
                ct = f"{st['cpu_temp_c']:.1f} C" if st.get("cpu_temp_c") is not None else "-"
                self.lbl_gs_stats.set_text(
                    f"State    : {st['state']}\n"
                    f"Renderer : {st['renderer']}\n"
                    f"FPS      : {st['fps']:.1f}   | Frames: {st['frames']}   | Verified Passes: {st['verified_passes']}\n"
                    f"GPU MHz  : {gmhz:<7} | CPU Temp: {ct} | Elapsed: {ms.format_elapsed(st['elapsed_s'])}"
                )
                self._set_gs_badge(st["errors"])
                return False

            GLib.idle_add(_ui)

        def _on_gpu_stress_log(self, msg):
            ts = datetime.now().strftime("%H:%M:%S")
            GLib.idle_add(
                lambda: self._append_textview(
                    self.gs_log_buf, self.gs_log_scroll, f"[{ts}] {msg}"
                ) or False
            )

        def _on_gpu_stress_done(self, st):
            def _ui():
                self.btn_gs_start.set_sensitive(True)
                self.btn_gs_stop.set_sensitive(False)
                self._log(
                    f"GPU 3D test finished ({st.get('stop_reason')}): "
                    f"frames={st['frames']}, verified={st['verified_passes']}, errors={st['errors']}"
                )
                return False

            GLib.idle_add(_ui)

        # --- System Actions ---
        def _on_persist_enable(self, _btn):
            boost = hw.get_boost_state()
            gpu = hw.get_gpu_info()
            extra = ""
            if boost == "1":
                extra += "\n• <b>CPU Boost is currently ON</b> — turbo clocks will apply at every boot."
            if gpu and gpu["max_hz"] > hw.GPU_STOCK_MAX_HZ:
                extra += f"\n• <b>GPU max is {gpu['max_mhz']} MHz</b> (>800 MHz stock) — will apply at every boot."
            if not self._ask_yes_no(
                "Enable Reboot Persistence",
                f"Save current CPU &amp; GPU settings to run on every boot via {hw.SYSTEMD_SERVICE_NAME}?{extra}\n\n"
                "Only persist settings after thorough stability testing!",
            ):
                return
            self._run_helper_action(["persist-enable"], "Enable Reboot Persistence")

        def _on_full_revert(self, _btn):
            if not self._ask_yes_no(
                "Full Revert to Stock",
                "This will restore baseline CPU/GPU settings, remove reboot persistence, "
                "uninstall CPU &amp; GPU DT overlays, and restore stock BL2 if modified.\n\nProceed?",
            ):
                return
            self._run_helper_action(["revert-all"], "Full Revert to Stock")

        def _ask_yes_no(self, title, markup_msg):
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.YES_NO,
                text=title,
            )
            dlg.format_secondary_markup(markup_msg)
            resp = dlg.run()
            dlg.destroy()
            return resp == Gtk.ResponseType.YES

        def _show_error(self, title, msg):
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=title,
            )
            dlg.format_secondary_text(str(msg))
            dlg.run()
            dlg.destroy()

        def _log(self, msg):
            ts = datetime.now().strftime("%H:%M:%S")
            end = self.log_buf.get_end_iter()
            self.log_buf.insert(end, f"[{ts}] {msg}\n")
            adj = self.log_scroll.get_vadjustment()
            if adj is not None:
                GLib.idle_add(lambda: adj.set_value(adj.get_upper()) or False)

        def on_close(self, _win, _event):
            if self.timer_id is not None:
                GLib.source_remove(self.timer_id)
                self.timer_id = None
            if self.gpu_runner and self.gpu_runner.running:
                self.gpu_runner.stop("Window closed")
                self.gpu_runner.wait(timeout=2.0)
            if self.mlucas_runner.running or self.mlucas_runner.workers:
                self.mlucas_runner.stop_sync("Window closed")
            self.daemon.close()
            Gtk.main_quit()
            return False

    win = N2UnleasherWindow()
    win.show_all()
    Gtk.main()


def main():
    parser = argparse.ArgumentParser(
        description=f"{APP_NAME} v{VERSION} — CPU, GPU & RAM overclocking, stress testing, and monitor for ODROID-N2 / N2+ / N2L / GO Ultra"
    )
    parser.add_argument("--selftest", action="store_true", help="Headless telemetry, GTK3, GPU 3D & Mlucas check")
    args = parser.parse_args()
    if args.selftest:
        sys.exit(run_selftest())
    launch_gui()


if __name__ == "__main__":
    main()
