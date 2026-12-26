# -*- coding: utf-8 -*-
"""
CNT Pick — Cong cu 1 NUT DUY NHAT: Dong goi CNT Pick.exe + Kiem tra & Day GitHub Release
Tu dong tron goi tu A -> Z:
  1. Kiem tra du file & cu phap 100% file Python (.py)
  2. Dong bo so phien ban vao raw_engine.py, build_cnt_pick.py & version.json
  3. Dong goi file dist\CNT Pick.exe bang PyInstaller ngay tren may
  4. Tu dong kiem tra/khoi tao Git, dong bo nhanh main (tu pull --rebase neu can)
  5. Tu dong tao & day tag vX.Y.Z len GitHub Releases (kich hoat GitHub Actions)
  6. Tu theo doi den khi ban Release co file .exe tren mang + mo san thu muc dist\

Cach dung:
  - Chay 1 nut tron goi: python auto_release_github.py --one-click
  - Chi kiem tra:        python auto_release_github.py --check-only
"""

from __future__ import annotations

import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


APP_NAME = "CNT Pick"
GITHUB_OWNER = "chutoanfoto"
GITHUB_REPO = "CNT-Pick"
REPO_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.git"
API_REPO_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
API_LATEST_RELEASE_URL = f"{API_REPO_URL}/releases/latest"
API_RUNS_URL = f"{API_REPO_URL}/actions/runs?per_page=3"

VERSION_ENGINE_FILE = "raw_engine.py"
BUILD_SCRIPT_FILE = "build_cnt_pick.py"
REQUIRED_FILES = [
    "app.py", "raw_engine.py", "quick_develop.py", "explorer_quicklook.py",
    "dialogs.py", "ai_culling.py", "ai_cull_workspace.py", "ai_studio_engine.py",
    "ui_icons.py", "build_cnt_pick.py", "requirements.txt", "cnt_pick.ico",
    "cnt_pick_512.png", ".gitignore", ".github/workflows/build_release.yml",
]


def _run(cmd: List[str], check: bool = False) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if check and proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"Lenh that bai: {cmd}")
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"Khong tim thay lenh: {cmd[0]}"


def _http_get_json(url: str, timeout: int = 12) -> Tuple[int, Optional[Dict[str, Any]], str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"{GITHUB_REPO}-OneClickRelease/2.0",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw), ""
    except urllib.error.HTTPError as e:
        return e.code, None, f"HTTP {e.code}"
    except Exception as exc:
        return 0, None, str(exc)


def read_local_version(here: str) -> str:
    fp = os.path.join(here, VERSION_ENGINE_FILE)
    if not os.path.isfile(fp):
        return "0.0.0"
    txt = open(fp, "r", encoding="utf-8", errors="ignore").read()
    m = re.search(r'APP_VERSION_STR\s*=\s*"([^"]+)"', txt)
    return m.group(1).strip() if m else "0.0.0"


def read_local_notes(here: str) -> str:
    vj_p = os.path.join(here, "version.json")
    if os.path.isfile(vj_p):
        try:
            vj = json.load(open(vj_p, "r", encoding="utf-8"))
            return str(vj.get("notes") or "").strip()
        except Exception:
            pass
    return ""


def parse_semver(ver: str) -> Tuple[int, int, int]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or "0"))[:3]]
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


def suggest_next_version(local_ver: str, remote_ver: str) -> str:
    a = parse_semver(local_ver)
    b = parse_semver(remote_ver)
    if a > b:
        return f"{a[0]}.{a[1]}.{a[2]}"
    top = max(a, b)
    return f"{top[0]}.{top[1]}.{top[2] + 1}"


def update_local_version_files(here: str, new_ver: str, notes: str = "") -> None:
    maj, min_, pat = parse_semver(new_ver)
    ver_str = f"{maj}.{min_}.{pat}"
    ver_tuple = f"({maj}, {min_}, {pat}, 0)"

    eng_p = os.path.join(here, VERSION_ENGINE_FILE)
    if os.path.isfile(eng_p):
        txt = open(eng_p, "r", encoding="utf-8").read()
        txt2 = re.sub(r'APP_VERSION_STR\s*=\s*"[^"]+"', f'APP_VERSION_STR = "{ver_str}"', txt, count=1)
        if txt2 != txt:
            with open(eng_p, "w", encoding="utf-8") as f:
                f.write(txt2)

    bld_p = os.path.join(here, BUILD_SCRIPT_FILE)
    if os.path.isfile(bld_p):
        txt = open(bld_p, "r", encoding="utf-8").read()
        txt2 = re.sub(r'APP_VERSION\s*=\s*\([^)]+\)', f'APP_VERSION = {ver_tuple}', txt, count=1)
        if txt2 != txt:
            with open(bld_p, "w", encoding="utf-8") as f:
                f.write(txt2)

    vj_p = os.path.join(here, "version.json")
    if os.path.isfile(vj_p):
        try:
            vj = json.load(open(vj_p, "r", encoding="utf-8"))
            vj["version"] = ver_str
            exe_asset = APP_NAME.replace(" ", ".") + ".exe"
            vj["download_url"] = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/v{ver_str}/{exe_asset}"
            if notes.strip():
                vj["notes"] = notes.strip()
            with open(vj_p, "w", encoding="utf-8") as f:
                json.dump(vj, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


def check_python_syntax(here: str) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    py_files = sorted(fn for fn in os.listdir(here) if fn.endswith(".py"))
    with tempfile.TemporaryDirectory() as td:
        for fn in py_files:
            fp = os.path.join(here, fn)
            try:
                py_compile.compile(fp, cfile=os.path.join(td, fn + "c"), doraise=True)
            except Exception as exc:
                errors.append(f"{fn}: {exc}")
    return len(errors) == 0, errors


def check_required_files(here: str) -> List[str]:
    return [rel for rel in REQUIRED_FILES if not os.path.isfile(os.path.join(here, rel))]


def check_github_remote_status() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "repo_reachable": False,
        "is_public": False,
        "latest_tag": "",
        "latest_ver": "0.0.0",
        "has_exe_asset": False,
        "exe_name": "",
        "error": "",
    }
    code, repo_data, err = _http_get_json(API_REPO_URL)
    if code == 200 and isinstance(repo_data, dict):
        info["repo_reachable"] = True
        info["is_public"] = not bool(repo_data.get("private", False))
    elif code == 404:
        info["error"] = f"Khong tim thay repo {GITHUB_OWNER}/{GITHUB_REPO} (hoac dang de Private)."
        return info
    else:
        info["error"] = f"Khong ket noi duoc GitHub API ({err})."
        return info

    rcode, rel_data, _ = _http_get_json(API_LATEST_RELEASE_URL)
    if rcode == 200 and isinstance(rel_data, dict):
        tag = str(rel_data.get("tag_name", "")).strip()
        info["latest_tag"] = tag
        info["latest_ver"] = tag.lstrip("vV ")
        for asset in rel_data.get("assets", []) or []:
            nm = str(asset.get("name", ""))
            if nm.lower().endswith(".exe"):
                info["has_exe_asset"] = True
                info["exe_name"] = nm
                break
    return info


def ensure_git_ready(here: str, auto_fix: bool = True) -> Tuple[bool, str]:
    rc, out, _ = _run(["git", "--version"])
    if rc != 0:
        if auto_fix and sys.platform.startswith("win"):
            print("  [CANH BAO] Chua co Git tren may — dang thu tu dong cai Git bang winget...")
            rc_w = subprocess.call(["winget", "install", "--id", "Git.Git", "-e", "--source", "winget"])
            if rc_w == 0:
                return False, "Da cai xong Git! Hay dong cua so nay va nhan lai nut 1 lan nua."
        return False, "Chua cai Git tren Windows! Cai nhanh bang lenh: winget install Git.Git"

    if not os.path.isdir(os.path.join(here, ".git")):
        if not auto_fix:
            return False, "Thu muc chua khoi tao Git (.git)."
        _run(["git", "init"], check=True)
        _run(["git", "branch", "-M", "main"])
        print("  [TU DONG] Da khoi tao Git repository va dat nhanh main.")

    rc_r, cur_remote, _ = _run(["git", "remote", "get-url", "origin"])
    if rc_r != 0 or not cur_remote:
        if auto_fix:
            _run(["git", "remote", "add", "origin", REPO_URL], check=True)
            print(f"  [TU DONG] Da gan remote origin -> {REPO_URL}")
        else:
            return False, f"Chua gan remote origin ({REPO_URL})."
    elif GITHUB_REPO.lower() not in cur_remote.lower():
        print(f"  [CANH BAO] Remote origin hien tai: {cur_remote} (du kien: {REPO_URL})")

    _, uname, _ = _run(["git", "config", "user.name"])
    _, uemail, _ = _run(["git", "config", "user.email"])
    if not uname and auto_fix:
        _run(["git", "config", "user.name", GITHUB_OWNER])
    if not uemail and auto_fix:
        _run(["git", "config", "user.email", f"{GITHUB_OWNER}@users.noreply.github.com"])

    return True, out


def kill_running_app_windows() -> None:
    if sys.platform.startswith("win"):
        subprocess.run(
            ["taskkill", "/F", "/IM", f"{APP_NAME}.exe"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def build_local_exe(here: str, portable: bool = False) -> Tuple[bool, str]:
    kill_running_app_windows()
    t0 = time.perf_counter()
    cmd = [sys.executable, os.path.join(here, BUILD_SCRIPT_FILE), "--no-open"]
    if portable:
        cmd.append("--portable")
    print(f"  -> Dang dong goi {APP_NAME}.exe bang PyInstaller (vui long cho ~1-2 phut)...")
    rc = subprocess.call(cmd)
    if rc != 0:
        return False, f"PyInstaller bao loi (ma {rc})."

    dist_dir = os.path.join(here, "dist")
    if portable:
        out_path = os.path.join(dist_dir, APP_NAME, f"{APP_NAME}.exe")
    else:
        out_path = os.path.join(dist_dir, f"{APP_NAME}.exe")
    if not os.path.isfile(out_path):
        return False, f"Khong tim thay file sau khi build: {out_path}"

    sz_mb = os.path.getsize(out_path) / (1024.0 * 1024.0)
    dt = time.perf_counter() - t0
    return True, f"{out_path} ({sz_mb:.1f} MB, mat {dt:.0f}s)"


def monitor_github_build(target_tag: str, timeout_sec: int = 420) -> None:
    print(f"\n[6/6] Dang theo doi GitHub Actions tao ban Release {target_tag}...")
    print("  (Ban co the dong cua so hoac bam Ctrl+C bat ky luc nao — GitHub van tu dong build tiep!)")
    t0 = time.time()
    last_status = ""
    while time.time() - t0 < timeout_sec:
        rcode, rel_data, _ = _http_get_json(API_LATEST_RELEASE_URL, timeout=10)
        if rcode == 200 and isinstance(rel_data, dict):
            tag = str(rel_data.get("tag_name", "")).strip()
            assets = [
                a.get("name", "")
                for a in (rel_data.get("assets") or [])
                if str(a.get("name", "")).lower().endswith(".exe")
            ]
            if tag == target_tag and assets:
                print(f"\n[THANH CONG 100%] Ban {target_tag} da len song tren GitHub Releases!")
                print(f"  -> File EXE online: {assets[0]}")
                print(f"  -> May ban be mo {APP_NAME} len se tu bao cap nhat {target_tag} ngay!")
                return

        acode, runs_data, _ = _http_get_json(API_RUNS_URL, timeout=10)
        if acode == 200 and isinstance(runs_data, dict):
            runs = runs_data.get("workflow_runs") or []
            if runs:
                top = runs[0]
                st = str(top.get("status", ""))
                conc = str(top.get("conclusion") or "")
                msg = f"  -> GitHub Actions: trang thai={st}" + (f", ket qua={conc}" if conc else "")
                if msg != last_status:
                    print(msg)
                    last_status = msg
                if st == "completed" and conc not in ("", "success"):
                    print(f"\n[LOI BUILD GITHUB] Trang thai: {conc}")
                    print(f"  -> Xem chi tiet tai: {top.get('html_url', '')}")
                    return
        time.sleep(15)
    print(f"\n[LUU Y] GitHub van dang build. Xem tiep tai: https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/actions")


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    check_only = "--check-only" in sys.argv
    one_click = "--one-click" in sys.argv

    print("==================================================================")
    print(f"  {APP_NAME} — 1 NUT DUY NHAT: DONG GOI .EXE & DAY GITHUB RELEASE")
    print("==================================================================")

    # [1/6] Kiem tra file bat buoc & cu phap Python
    print("\n[1/6] Kiem tra file & cu phap toan bo ma nguon Python...")
    missing = check_required_files(here)
    if missing:
        print("  [LOI] Thieu cac file sau:")
        for m in missing:
            print(f"    - {m}")
        return 1
    ok_syn, syn_errs = check_python_syntax(here)
    if not ok_syn:
        print("  [LOI] Phat hien loi cu phap Python:")
        for e in syn_errs:
            print(f"    - {e}")
        return 1
    print(f"  [OK] Du {len(REQUIRED_FILES)} file quan trong va 100% file Python khong loi.")

    # Doc thong tin phien ban cuc bo & GitHub
    local_ver = read_local_version(here)
    gh = check_github_remote_status()
    if gh["repo_reachable"]:
        vis = "Public (Chuan)" if gh["is_public"] else "Private (CANH BAO: Can de Public de app tai update!)"
        print(f"  [OK] GitHub: {GITHUB_OWNER}/{GITHUB_REPO} | Che do: {vis}")
        if gh["latest_tag"]:
            exe_st = f"Co {gh['exe_name']}" if gh["has_exe_asset"] else "Chua co .exe"
            print(f"  [OK] Release moi nhat tren GitHub: {gh['latest_tag']} ({exe_st})")
    else:
        print(f"  [CANH BAO] {gh['error']}")
    print(f"  [THONG TIN] Phien ban trong code hien tai: v{local_ver}")

    if check_only:
        ok_git, git_msg = ensure_git_ready(here, auto_fix=False)
        print(f"  [{'OK' if ok_git else 'CANH BAO'}] {git_msg}")
        print("\n[HOAN TAT KIEM TRA] Moi thu da san sang!")
        return 0

    # Chon che do (Enter = mac dinh Build EXE + Day GitHub luon!)
    suggested = suggest_next_version(local_ver, gh.get("latest_ver", "0.0.0"))
    print("\n------------------------------------------------------------------")
    print("  CHON THAO TAC (chi can bam Enter de lam ca 2 tu dong):")
    print("    [Enter / 1] Build CNT Pick.exe tren may + Day len GitHub Releases")
    print("    [2]         Chi Build CNT Pick.exe tren may (khong day GitHub)")
    print("    [3]         Chi Day code & tag len GitHub (GitHub tu build .exe)")
    print("    [4]         Build ban Portable (thu muc) + Day len GitHub")
    print("------------------------------------------------------------------")
    mode_in = input("  -> Chon [Enter = 1]: ").strip()
    if mode_in not in ("", "1", "2", "3", "4"):
        mode_in = "1"
    do_build_exe = mode_in in ("", "1", "2", "4")
    do_portable = (mode_in == "4")
    do_push_github = mode_in in ("", "1", "3", "4")

    ver_in = input(f"  -> Phien ban phat hanh [Enter = {suggested}]: ").strip()
    target_ver = ver_in.lstrip("vV ") if ver_in else suggested
    if not re.match(r"^\d+\.\d+\.\d+$", target_ver):
        print(f"  [LOI] Phien ban khong hop le: '{target_ver}' (can dang X.Y.Z, vd: {suggested})")
        return 1
    target_tag = f"v{target_ver}"

    note_in = ""
    if do_push_github:
        note_in = input("  -> Ghi chu cap nhat ngan (Enter de giu ghi chu trong version.json): ").strip()

    # [2/6] Dong bo phien ban
    print(f"\n[2/6] Dong bo phien ban v{target_ver} vao code...")
    update_local_version_files(here, target_ver, notes=note_in)
    print(f"  [OK] Da cap nhat v{target_ver} vao raw_engine.py, build_cnt_pick.py & version.json.")

    # [3/6] Dong goi file .exe tren may
    built_exe_info = ""
    if do_build_exe:
        print(f"\n[3/6] Dong goi {APP_NAME}.exe tren may...")
        ok_b, b_msg = build_local_exe(here, portable=do_portable)
        if not ok_b:
            print(f"  [LOI BUILD] {b_msg}")
            return 1
        built_exe_info = b_msg
        print(f"  [OK] Da dong goi xong: {built_exe_info}")
    else:
        print("\n[3/6] Bo qua dong goi .exe tren may (GitHub Actions se tu build).")

    # [4/6] & [5/6] Day len GitHub & Tag Release
    if do_push_github:
        print("\n[4/6] Kiem tra Git & day ma nguon len GitHub (nhanh main)...")
        ok_git, git_msg = ensure_git_ready(here, auto_fix=True)
        if not ok_git:
            print(f"  [LOI] {git_msg}")
            return 1
        print(f"  [OK] {git_msg}")

        _run(["git", "add", "-A"], check=True)
        _, st_out, _ = _run(["git", "status", "--porcelain"])
        if st_out:
            commit_msg = f"Release {target_tag}" + (f" - {note_in}" if note_in else "")
            rc_c, _, err_c = _run(["git", "commit", "-m", commit_msg])
            if rc_c != 0:
                print(f"  [LOI] git commit that bai: {err_c}")
                return 1
            print(f"  [OK] Da commit: {commit_msg}")
        else:
            print("  [THONG TIN] Khong co thay doi file moi — giu nguyen commit hien tai.")

        rc_p, _, err_p = _run(["git", "push", "-u", "origin", "main"])
        if rc_p != 0:
            print("  [TU DONG] Nhanh main tren GitHub co thay doi truoc — dang tu pull --rebase va push lai...")
            rc_pl, _, err_pl = _run(["git", "pull", "--rebase", "origin", "main"])
            if rc_pl != 0:
                print(f"  [LOI] Khong tu dong pull --rebase duoc: {err_pl}")
                return 1
            rc_p, _, err_p = _run(["git", "push", "-u", "origin", "main"])
            if rc_p != 0:
                print(f"  [LOI] Push main that bai: {err_p}")
                return 1
        print("  [OK] Da day code len nhanh main thanh cong!")

        print(f"\n[5/6] Day tag {target_tag} de kich hoat GitHub Releases...")
        _run(["git", "tag", "-f", target_tag], check=True)
        rc_t, _, err_t = _run(["git", "push", "-f", "origin", target_tag])
        if rc_t != 0:
            print(f"  [LOI] Day tag {target_tag} that bai: {err_t}")
            return 1
        print(f"  [OK] Da day tag {target_tag} thanh cong!")

        try:
            monitor_github_build(target_tag)
        except KeyboardInterrupt:
            print("\n  [THONG TIN] Da dung theo doi — GitHub Actions van tiep tuc build tren mang.")
    else:
        print("\n[4/6 - 6/6] Da bo qua day GitHub theo lua chon cua ban.")

    # Mo thu muc dist\ chua CNT Pick.exe de dung ngay!
    dist_dir = os.path.join(here, "dist")
    if do_build_exe and sys.platform.startswith("win") and os.path.isdir(dist_dir):
        print(f"\n[HOAN TAT] File EXE tren may cua ban da san sang tai:\n  -> {built_exe_info}")
        try:
            os.startfile(dist_dir)
        except Exception:
            pass
    elif not one_click:
        print("\n[HOAN TAT] Xong toan bo quy trinh!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
