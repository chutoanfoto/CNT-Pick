# -*- coding: utf-8 -*-
"""
CNT Pick — Cong cu Tu dong Kiem tra & Day Ban Update len GitHub Releases
Chuc nang:
  1. Kiem tra toan bo cu phap Python (.py) — chan day code loi
  2. Kiem tra day du icon, workflow GitHub Actions va file cau hinh
  3. Kiem tra Git, tu khoi tao repo & gan remote origin (https://github.com/chutoanfoto/CNT-Pick.git)
  4. Kiem tra trang thai repo GitHub (Public/Private) & phien ban Release moi nhat tren mang
  5. Tu dong dong bo phien ban trong code -> commit -> push main -> day tag vX.Y.Z
  6. Tu dong theo doi tien trinh GitHub Actions build .exe & bao ngay khi Release da san sang!

Cach dung:
  - Chay tuong tac:  python auto_release_github.py
  - Chi kiem tra:    python auto_release_github.py --check-only
"""

from __future__ import annotations

import json
import os
import py_compile
import re
import shutil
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
REQUIRED_FILES = ['app.py', 'raw_engine.py', 'quick_develop.py', 'explorer_quicklook.py', 'dialogs.py', 'ai_culling.py', 'ai_cull_workspace.py', 'ai_studio_engine.py', 'ui_icons.py', 'build_cnt_pick.py', 'requirements.txt', 'cnt_pick.ico', 'cnt_pick_512.png', '.gitignore', '.github/workflows/build_release.yml']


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
            "User-Agent": f"{GITHUB_REPO}-AutoRelease/1.0",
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


def parse_semver(ver: str) -> Tuple[int, int, int]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or "0"))[:3]]
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


def suggest_next_version(local_ver: str, remote_ver: str) -> str:
    a = parse_semver(local_ver)
    b = parse_semver(remote_ver)
    top = max(a, b)
    if a > b:
        return f"{a[0]}.{a[1]}.{a[2]}"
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
    missing: List[str] = []
    for rel in REQUIRED_FILES:
        if not os.path.isfile(os.path.join(here, rel)):
            missing.append(rel)
    return missing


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
        return False, "Chua cai Git tren Windows! Hay cai nhanh bang lenh: winget install Git.Git"

    if not os.path.isdir(os.path.join(here, ".git")):
        if not auto_fix:
            return False, "Thu muc chua khoi tao Git (.git)."
        _run(["git", "init"], check=True)
        _run(["git", "branch", "-M", "main"])
        print("  [TU DONG SUA] Da khoi tao Git repository va dat nhanh main.")

    rc_r, cur_remote, _ = _run(["git", "remote", "get-url", "origin"])
    if rc_r != 0 or not cur_remote:
        if auto_fix:
            _run(["git", "remote", "add", "origin", REPO_URL], check=True)
            print(f"  [TU DONG SUA] Da gan remote origin -> {REPO_URL}")
        else:
            return False, f"Chua gan remote origin ({REPO_URL})."
    elif GITHUB_REPO.lower() not in cur_remote.lower():
        print(f"  [CANH BAO] Remote origin hien tai: {cur_remote} (du kien: {REPO_URL})")

    # Ensure git user.name & user.email are configured
    _, uname, _ = _run(["git", "config", "user.name"])
    _, uemail, _ = _run(["git", "config", "user.email"])
    if not uname and auto_fix:
        _run(["git", "config", "user.name", GITHUB_OWNER])
        print(f"  [TU DONG SUA] Da dat git user.name = {GITHUB_OWNER}")
    if not uemail and auto_fix:
        _run(["git", "config", "user.email", f"{GITHUB_OWNER}@users.noreply.github.com"])
        print(f"  [TU DONG SUA] Da dat git user.email = {GITHUB_OWNER}@users.noreply.github.com")

    return True, out


def monitor_github_build(target_tag: str, timeout_sec: int = 420) -> None:
    print(f"\n[THEO DOI TU DONG] Dang cho GitHub Actions build .exe cho {target_tag}...")
    print("  (Ban co the bam Ctrl+C de thoat bat ky luc nao — GitHub van tu build tiep!)")
    t0 = time.time()
    last_status = ""
    while time.time() - t0 < timeout_sec:
        rcode, rel_data, _ = _http_get_json(API_LATEST_RELEASE_URL, timeout=10)
        if rcode == 200 and isinstance(rel_data, dict):
            tag = str(rel_data.get("tag_name", "")).strip()
            assets = [a.get("name", "") for a in (rel_data.get("assets") or []) if str(a.get("name", "")).lower().endswith(".exe")]
            if tag == target_tag and assets:
                print(f"\n[THANH CONG 100%] Ban {target_tag} da len song tren GitHub Releases!")
                print(f"  -> File EXE: {assets[0]}")
                print(f"  -> Link API: {API_LATEST_RELEASE_URL}")
                print(f"  -> Moi may dang chay {APP_NAME} se tu dong hien thong bao cap nhat 1 cham!")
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
                    print(f"\n[LOI BUILD] GitHub Actions ket thuc voi trang thai: {conc}")
                    print(f"  -> Mo link de xem log chi tiet: {top.get('html_url', '')}")
                    return
        time.sleep(15)
    print(f"\n[LUU Y] Qua {timeout_sec}s van dang build. Xem tiep tai: https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/actions")


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    check_only = "--check-only" in sys.argv

    print("==================================================================")
    print(f"  {APP_NAME} — TU DONG KIEM TRA & DAY BAN UPDATE LEN GITHUB")
    print("==================================================================")

    # 1. Check required files
    print("\n[1/5] Kiem tra danh sach file bat buoc...")
    missing = check_required_files(here)
    if missing:
        print("  [LOI] Thieu cac file sau:")
        for m in missing:
            print(f"    - {m}")
        return 1
    print(f"  [OK] Du tat ca {len(REQUIRED_FILES)} file quan trong (code, icon, workflow).")

    # 2. Check Python syntax
    print("\n[2/5] Kiem tra cu phap toan bo file Python (.py)...")
    ok_syn, syn_errs = check_python_syntax(here)
    if not ok_syn:
        print("  [LOI] Phat hien loi cu phap Python:")
        for e in syn_errs:
            print(f"    - {e}")
        return 1
    print("  [OK] 100% file Python khong co loi cu phap.")

    # 3. Check Git setup
    print("\n[3/5] Kiem tra Git & ket noi kho ma nguon...")
    ok_git, git_msg = ensure_git_ready(here, auto_fix=(not check_only))
    if not ok_git:
        print(f"  [LOI] {git_msg}")
        return 1
    print(f"  [OK] {git_msg}")

    # 4. Check GitHub Repo & Latest Release online
    print(f"\n[4/5] Kiem tra truc tuyen GitHub ({GITHUB_OWNER}/{GITHUB_REPO})...")
    local_ver = read_local_version(here)
    gh = check_github_remote_status()
    if gh["repo_reachable"]:
        vis = "Public (Chuan)" if gh["is_public"] else "Private (CANH BAO: App se khong doc duoc update!)"
        print(f"  [OK] Repo: {GITHUB_OWNER}/{GITHUB_REPO} | Che do: {vis}")
        if gh["latest_tag"]:
            exe_st = f"Co {gh['exe_name']}" if gh["has_exe_asset"] else "Chua co file .exe"
            print(f"  [OK] Release moi nhat tren GitHub: {gh['latest_tag']} ({exe_st})")
        else:
            print("  [THONG TIN] Repo chua co ban Release nao.")
    else:
        print(f"  [CANH BAO] {gh['error']}")

    print(f"  [THONG TIN] Phien ban hien tai trong code: v{local_ver}")

    if check_only:
        print("\n[HOAN TAT KIEM TRA] Moi thu da san sang de day len GitHub!")
        return 0

    # 5. Interactive Version Sync, Commit, Push & Tag
    suggested = suggest_next_version(local_ver, gh.get("latest_ver", "0.0.0"))
    print("\n[5/5] Chuan bi day ban cap nhat len GitHub:")
    ver_in = input(f"  -> Nhap phien ban muon phat hanh [Enter = {suggested}]: ").strip()
    target_ver = ver_in.lstrip("vV ") if ver_in else suggested
    if not re.match(r"^\d+\.\d+\.\d+$", target_ver):
        print(f"  [LOI] Dinh dang phien ban khong hop le: '{target_ver}' (can dang X.Y.Z, vd: {suggested})")
        return 1
    target_tag = f"v{target_ver}"

    note_in = input("  -> Ghi chu cap nhat ngan (Enter de bo qua): ").strip()
    update_local_version_files(here, target_ver, notes=note_in)
    print(f"  [OK] Da dong bo phien ban v{target_ver} vao {VERSION_ENGINE_FILE} & {BUILD_SCRIPT_FILE}.")

    # Stage & commit
    _run(["git", "add", "."], check=True)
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

    # Push main branch
    print("  -> Dang day ma nguon len nhanh main (GitHub)...")
    rc_p, _, err_p = _run(["git", "push", "-u", "origin", "main"])
    if rc_p != 0:
        print(f"  [CANH BAO] Push main bi tu choi (co the repo tren GitHub da co README/commit truoc).")
        ans = input("  -> Ban co muon tu dong 'git pull --rebase' roi push lai khong? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"):
            rc_pl, _, err_pl = _run(["git", "pull", "--rebase", "origin", "main"])
            if rc_pl != 0:
                print(f"  [LOI] Khong tu dong pull duoc: {err_pl}")
                return 1
            rc_p, _, err_p = _run(["git", "push", "-u", "origin", "main"])
        if rc_p != 0:
            print(f"  [LOI] Push main that bai: {err_p}")
            return 1
    print("  [OK] Da day ma nguon len nhanh main thanh cong!")

    # Tag & push tag to trigger GitHub Actions
    _run(["git", "tag", "-f", target_tag], check=True)
    rc_t, _, err_t = _run(["git", "push", "-f", "origin", target_tag])
    if rc_t != 0:
        print(f"  [LOI] Day tag {target_tag} that bai: {err_t}")
        return 1
    print(f"  [OK] Da day tag {target_tag} -> GitHub Actions da bat dau tu dong build .exe!")

    watch = input("\n  -> Co muon theo doi tu dong cho den khi build xong .exe khong? [Y/n]: ").strip().lower()
    if watch in ("", "y", "yes"):
        try:
            monitor_github_build(target_tag)
        except KeyboardInterrupt:
            print("\n  [THONG TIN] Da thoat theo doi. GitHub Actions van tiep tuc build tren mang.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
