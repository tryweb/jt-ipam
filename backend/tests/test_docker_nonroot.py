"""Docker 映像的後端以非特權帳號執行（內部原始碼掃描：Dockerfile Default User Privilege）。

以前 backend 階段沒有 USER，uvicorn、同步排程都是 root：程式一旦被打穿，攻擊者在容器內就是 root。
systemd 安裝本來就用專用帳號 jtipam；Docker 版照做。
"""
from __future__ import annotations

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[2] / "deploy" / "docker" / "Dockerfile"


def _stage(name: str) -> list[str]:
    lines = DOCKERFILE.read_text().splitlines()
    out: list[str] = []
    inside = False
    for ln in lines:
        m = re.match(r"^FROM\s+\S+\s+AS\s+(\S+)", ln, re.I)
        if m:
            inside = m.group(1) == name
            continue
        if inside:
            out.append(ln)
    return out


def test_backend_stage_drops_root_before_running() -> None:
    stage = _stage("backend")
    users = [i for i, ln in enumerate(stage) if re.match(r"^USER\s+", ln)]
    assert users, "backend 階段沒有 USER，容器會以 root 執行"
    last_user = stage[users[-1]].split()[1]
    assert last_user not in ("root", "0", "0:0")
    # USER 要在 ENTRYPOINT / CMD 之前，且之後不再有 RUN（否則會以為已降權但其實還在 root 下做事）
    entry = next(i for i, ln in enumerate(stage) if ln.startswith(("ENTRYPOINT", "CMD")))
    assert users[-1] < entry
    assert not any(ln.startswith("RUN") for ln in stage[users[-1]:])


def test_backend_stage_prepares_the_writable_data_dir() -> None:
    # 執行期會寫 /var/lib/jt-ipam（上傳、稽核錨定、GeoIP）；非 root 帳號要有這個目錄的擁有權
    text = "\n".join(_stage("backend"))
    assert re.search(r"install\s+-d\b[^\n]*-o\s+jtipam[^\n]*/var/lib/jt-ipam", text)


def test_frontend_stage_installs_from_the_lockfile_with_pnpm() -> None:
    # 前端是 pnpm 管理（package.json 的 packageManager、pnpm.overrides）：用 npm install 會讀不懂
    # 而直接失敗，且不照 pnpm-lock.yaml 鎖定版本。照 scripts/jt-ipam.sh 的作法用 pnpm --frozen-lockfile。
    text = "\n".join(_stage("frontend"))
    assert "pnpm-lock.yaml" in text
    assert re.search(r"pnpm\s+install\s+--frozen-lockfile", text)
    assert not re.search(r"\bnpm\s+install\b", text)


def test_no_os_package_installs_in_any_stage() -> None:
    # 內部原始碼掃描 12-07（Dockerfile Misconfiguration: Dependency Confusion）：RUN apt-get / apk add
    # 不帶版本，建置當天鏡像站有什麼就裝什麼。依賴都有預編 wheel、web 用已含 openssl 的 Debian 版 nginx，
    # 不必裝任何系統套件；固定版本號又會在上游出安全更新、舊版下架時讓客戶 update.sh 建置失敗
    run = [ln for ln in DOCKERFILE.read_text().splitlines() if not ln.lstrip().startswith("#")]
    text = "\n".join(run)
    assert not re.search(r"\b(apt-get|apt|apk|yum|dnf|zypper|microdnf)\s+(-\S+\s+)*(install|add)\b", text)


def test_backend_installs_wheels_only_and_waits_without_pg_isready() -> None:
    # 沒有編譯工具：pip 一律只拿預編 wheel，哪天某個套件只剩原始碼就在建置時明講，而不是編到一半失敗
    assert re.search(r"pip install --only-binary=:all:", "\n".join(_stage("backend")))
    entry = (DOCKERFILE.parent / "entrypoint-backend.sh").read_text()
    assert "pg_isready" not in entry and "asyncpg.connect" in entry


def test_web_stage_base_ships_openssl_for_the_first_run_certificate() -> None:
    # entrypoint-web.sh 用 openssl 產生第一次啟動的自簽憑證；alpine 版 nginx 沒有 openssl
    base = next(re.match(r"^FROM\s+(\S+)\s+AS\s+web", ln, re.I).group(1)
                for ln in DOCKERFILE.read_text().splitlines() if re.match(r"^FROM\s+\S+\s+AS\s+web", ln, re.I))
    assert base.startswith("nginx:") and "alpine" not in base
    assert "openssl req" in (DOCKERFILE.parent / "entrypoint-web.sh").read_text()


# ── tryweb 的分離式 Dockerfile（GHCR 預建映像 / docker compose 使用）也要非 root ──
ROOT = Path(__file__).resolve().parents[2]


def _last_stage(path: Path) -> list[str]:
    lines = path.read_text().splitlines()
    start = max(i for i, ln in enumerate(lines) if re.match(r"^FROM\s+", ln, re.I))
    return lines[start + 1:]


def _assert_drops_root_before_entrypoint(stage: list[str]) -> None:
    users = [i for i, ln in enumerate(stage) if re.match(r"^USER\s+", ln)]
    assert users, "stage 沒有 USER，容器會以 root 執行"
    assert stage[users[-1]].split()[1] not in ("root", "0", "0:0")
    entry = next(i for i, ln in enumerate(stage) if ln.startswith(("ENTRYPOINT", "CMD")))
    assert users[-1] < entry
    assert not any(ln.startswith("RUN") for ln in stage[users[-1]:])


def test_tryweb_backend_image_runs_as_nonroot_and_owns_data_dir() -> None:
    stage = _last_stage(ROOT / "backend" / "Dockerfile")
    _assert_drops_root_before_entrypoint(stage)
    assert re.search(r"^USER\s+jtipam$", "\n".join(stage), re.M)
    # 執行期寫入的 /var/lib/jt-ipam（上傳、稽核錨定、GeoIP）需由 jtipam 擁有
    assert re.search(r"install\s+-d\b[^\n]*-o\s+jtipam[^\n]*/var/lib/jt-ipam", "\n".join(stage))


def test_tryweb_frontend_nginx_runs_as_nonroot_on_unprivileged_port() -> None:
    stage = _last_stage(ROOT / "frontend" / "Dockerfile")
    _assert_drops_root_before_entrypoint(stage)
    assert re.search(r"^USER\s+nginx$", "\n".join(stage), re.M)
    assert re.search(r"^EXPOSE\s+8080$", "\n".join(stage), re.M)
    conf = (ROOT / "deploy" / "nginx" / "jt-ipam-docker.conf").read_text()
    assert re.search(r"^\s*listen\s+8080;", conf, re.M)
    assert not re.search(r"^\s*listen\s+80;", conf, re.M)
    main_conf = (ROOT / "deploy" / "nginx" / "nginx-docker-main.conf").read_text()
    assert "pid /tmp/nginx.pid;" in main_conf
    # master 以非 root 執行時，pid/暫存路徑不能指到 root-only 位置
    assert "/var/run/nginx.pid" not in main_conf


def test_offline_bundle_template_matches_nonroot_ports_and_healthcheck() -> None:
    # 離線包由 build-docker-package.sh 產生 docker-compose.yml；upgrade.sh 會等 frontend 變 healthy。
    # 若模板少了 healthcheck，離線升級會空等 240 秒後才警告。
    template = (ROOT / "scripts" / "build-docker-package.sh").read_text()
    assert '\\${FRONTEND_PORT:-8080}:8080' in template
    assert "http://localhost:8080/healthz" in template


def test_compose_matches_nonroot_ports_and_docker_socket_group() -> None:
    compose = (ROOT / "docker-compose.yml").read_text()
    assert '"8080:8080"' in compose
    assert "http://localhost:8080/healthz" in compose
    assert re.search(r"group_add:\s*\n\s*-\s*\"\$\{DOCKER_GID:-", compose)
    # 舊版 root 建立的 uploads volume 要在 backend 啟動前修正擁有者
    assert "uploads-init:" in compose
    assert "service_completed_successfully" in compose
    assert "chown" in compose
    assert "10001:10001" in compose


def test_tryweb_backend_entrypoint_warns_when_docker_socket_is_inaccessible() -> None:
    # 非 root + 缺 DOCKER_GID 時，System Logs 頁 503；啟動 log 也要直接說明修法，
    # 尤其是從舊版 upgrade.sh 過渡升級時（舊腳本不會自動寫 DOCKER_GID）。
    entry = (ROOT / "backend" / "scripts" / "docker-entrypoint.sh").read_text()
    assert "/var/run/docker.sock" in entry
    assert "DOCKER_GID" in entry
    assert "System Logs page will be unavailable" in entry
