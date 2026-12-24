"""Submit to the owner's Flow Manager queue through its private Unix socket."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import time
import uuid
from pathlib import Path
from typing import Any, cast

import click
import httpx

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_profiles import SOCKET

_FLOW = SOCKET.with_name("flow.sock")
_MEDIA = re.compile(r"\d{4}-\d{2}-\d{2}/item-\d+-[a-f0-9]+-\d+\.(?:png|webp|jpg|mp4)")


def _client() -> httpx.Client:
    try:
        folder = _FLOW.parent.lstat()
        sock = _FLOW.lstat()
        if (
            stat.S_ISDIR(folder.st_mode)
            and not folder.st_mode & 0o077
            and stat.S_ISSOCK(sock.st_mode)
            and folder.st_uid == sock.st_uid == os.getuid()
        ):
            return httpx.Client(
                transport=httpx.HTTPTransport(uds=str(_FLOW)),
                base_url="http://localhost/api/",
                trust_env=False,
                timeout=20,
            )
    except OSError:
        pass
    raise click.ClickException("Flow Manager chưa chạy hoặc socket không thuộc người dùng.")


def _frame(path: Path) -> dict[str, str]:
    formats = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}
    fmt = formats.get(path.suffix.lower())
    if not fmt or not 100 <= path.stat().st_size <= 20 * 1024**2:
        raise click.UsageError("Khung đầu cần là PNG, JPEG hoặc WebP, tối đa 20 MiB.")
    return {"mime": "image/" + fmt, "data": base64.b64encode(path.read_bytes()).decode("ascii")}


def _request(
    client: httpx.Client, route: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    try:
        res = client.post(route, json=body) if body else client.get(route)
        data = res.json()
        if not isinstance(data, dict):
            raise ValueError
        data = cast("dict[str, Any]", data)
        if not res.is_success:
            raise click.ClickException(str(data.get("error") or "Kiểm tra phiên bản Flow Manager."))
        return data
    except (httpx.HTTPError, ValueError) as exc:
        hint = " Kiểm tra hàng đợi trước khi gửi lại." if body else ""
        raise click.ClickException("Không nhận được phản hồi từ Flow Manager." + hint) from exc


def _result(client: httpx.Client, job_id: str, wait: bool, timeout: int) -> dict[str, Any]:
    if not re.fullmatch(r"job-\d+-[a-f0-9]+", job_id):
        raise click.UsageError("Mã việc không hợp lệ.")
    deadline = time.monotonic() + timeout
    while True:
        job = _request(client, "jobs/" + job_id)
        if not wait or job.get("status") not in {"queued", "assigned"}:
            break
        if time.monotonic() >= deadline:
            raise click.ClickException(f"Hết thời gian chờ. Việc {job_id} chưa bị hủy.")
        time.sleep(1)
    job["files"] = [
        str(_FLOW.parent.parent / "images" / name)
        for name in [*job.get("images", []), *job.get("videos", [])]
        if _MEDIA.fullmatch(name)
    ]
    return job


def _submission(options: dict[str, Any]) -> dict[str, Any]:
    prompt = (options["prompt"] or "").strip()
    if not options["yes"] or not 1 <= len(prompt) <= 5000:
        raise click.UsageError("Cần --prompt (1–5000 ký tự) và --yes để gửi việc.")
    kind = options["kind"] or "t2i"
    cap = options["max_credits"] or 0
    if kind == "t2i" and (cap or options["duration"]):
        raise click.UsageError("Ảnh tự động chỉ dùng 0 credit và không có thời lượng.")
    if kind != "t2i" and cap <= 0:
        raise click.UsageError("Video cần --max-credits lớn hơn 0.")
    frame = options["initial_frame"]
    if (kind == "i2v") != bool(frame):
        raise click.UsageError("Chỉ i2v yêu cầu --initial-frame.")
    return {
        "kind": kind,
        "prompt": prompt,
        "aspect": options["aspect"] or "9:16",
        "maxCredits": cap,
        "frame": _frame(frame) if frame else None,
        "duration": options["duration"],
        "model": options["model"],
        "confirmed": True,
        "key": options["key"] or uuid.uuid4().hex,
    }


@spends_credits(True)
@click.command("dispatch")
@click.option(
    "--check", is_flag=True, help="Show online profiles and ready image accounts, no job."
)
@click.option("--job-id", help="Look up an existing job without submitting.")
@click.option("--prompt")
@click.option("--kind", type=click.Choice(["t2i", "t2v", "i2v"]), help="Default: t2i.")
@click.option("--aspect", type=click.Choice(["9:16", "16:9"]), help="Default: 9:16.")
@click.option(
    "--max-credits", type=click.IntRange(0, 10000), help="Required positive cap for video."
)
@click.option("--initial-frame", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--model", help="Model label visible in Flow.")
@click.option("--duration", type=click.IntRange(1, 60))
@click.option("--key", help="Stable request key for safe retries.")
@click.option(
    "--yes", is_flag=True, help="Allow a selected Chrome profile to use quota or credits."
)
@click.option("--wait", is_flag=True, help="Wait for completion and report local result paths.")
@click.option("--timeout", type=click.IntRange(min=1), default=1800)
def dispatch(check: bool, job_id: str | None, wait: bool, timeout: int, **options: Any) -> None:
    """Queue one Flow job on the Mac. Selects any opted-in project. Prints JSON."""
    if check and (job_id or wait) or (check or job_id) and any(options.values()):
        raise click.UsageError("Dùng --check hoặc --job-id riêng với các tùy chọn tạo.")
    body = None if check or job_id else _submission(options)
    with _client() as client:
        if job_id:
            data = _result(client, job_id, wait, timeout)
        else:
            if body:
                click.echo(f"key={body['key']}", err=True)
            data = _request(client, "dispatch", body)
            if wait:
                click.echo(f"job={data['id']}", err=True)
                data = _result(client, data["id"], True, timeout)
    click.echo(json.dumps(data, ensure_ascii=False))
    if data.get("status") in {"failed", "cancelled"}:
        raise click.exceptions.Exit(1)
