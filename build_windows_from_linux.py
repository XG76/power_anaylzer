#!/usr/bin/env python3
"""在 GitHub 的 Windows runner 上构建，然后下载 exe 到本机。"""

import argparse
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path


WORKFLOW = "build-windows.yml"
ARTIFACT = "kaco-power-analyzer-windows"
EXE_NAME = "kaco-power-analyzer.exe"
POLL_SECONDS = 10
MAX_WAIT_SECONDS = 45 * 60


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        redirected = super().redirect_request(request, response, code, message, headers, new_url)
        if redirected is not None and urllib.parse.urlsplit(new_url).netloc != urllib.parse.urlsplit(request.full_url).netloc:
            redirected.remove_header("Authorization")
        return redirected


def api_request(url, token, payload=None, timeout=60):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url, data=data,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "kaco-power-analyzer-build",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    opener = urllib.request.build_opener(SafeRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        return response.read()


def select_run(runs, build_id):
    return next((run for run in runs if run.get("display_title") == "Windows build " + build_id), None)


def extract_executable(archive_bytes, output):
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        matches = [name for name in archive.namelist() if Path(name).name == EXE_NAME]
        if len(matches) != 1:
            raise ValueError("构件中找不到唯一的 " + EXE_NAME)
        output.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(matches[0]) as source, output.open("wb") as target:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                target.write(chunk)
    with output.open("rb") as executable:
        valid = executable.read(2) == b"MZ"
    if not valid:
        output.unlink(missing_ok=True)
        raise ValueError("下载的文件不是有效的 Windows PE 可执行文件")


def main():
    parser = argparse.ArgumentParser(description="在 GitHub Actions 的 Windows runner 上打包 exe，并下载到 Linux")
    parser.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY"), help="GitHub 仓库 owner/repo")
    parser.add_argument("--ref", default=os.getenv("GITHUB_REF_NAME", "main"), help="已推送且包含构建工作流的分支")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "dist" / EXE_NAME)
    args = parser.parse_args()
    token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not args.repo or len(args.repo.split("/")) != 2 or not all(args.repo.split("/")) or not token:
        parser.error("请提供 --repo owner/repo，并设置 GH_TOKEN 或 GITHUB_TOKEN")
    if not (Path(__file__).resolve().parent / ".github" / "workflows" / WORKFLOW).is_file():
        parser.error("项目中缺少 Windows 构建工作流")

    base = "https://api.github.com/repos/" + args.repo
    build_id = uuid.uuid4().hex
    workflow_url = base + "/actions/workflows/" + WORKFLOW
    print("触发 Windows 构建：", args.repo, args.ref, build_id, flush=True)
    api_request(workflow_url + "/dispatches", token, {"ref": args.ref, "inputs": {"build_id": build_id}})

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    run = None
    last_status = None
    while time.monotonic() < deadline:
        payload = json.loads(api_request(workflow_url + "/runs?event=workflow_dispatch&per_page=100", token))
        run = select_run(payload.get("workflow_runs", []), build_id)
        if run is not None:
            status = (run["status"], run.get("conclusion"))
            if status != last_status:
                print("构建状态：", *status, run["html_url"], flush=True)
                last_status = status
            if run["status"] == "completed":
                break
        time.sleep(POLL_SECONDS)
    else:
        raise TimeoutError("等待 Windows 构建超时，请在 GitHub Actions 中查看状态")
    if run.get("conclusion") != "success":
        raise RuntimeError("Windows 构建未成功：" + run["html_url"])

    artifacts = json.loads(api_request(base + "/actions/runs/" + str(run["id"]) + "/artifacts", token))
    artifact = next((item for item in artifacts.get("artifacts", [])
                     if item["name"] == ARTIFACT and not item["expired"]), None)
    if artifact is None:
        raise RuntimeError("构建成功，但未找到 exe 构件：" + run["html_url"])
    print("下载 Windows 构件…", flush=True)
    archive = api_request(artifact["archive_download_url"], token, timeout=300)
    extract_executable(archive, args.output)
    print("完成：", args.output.resolve(), "（", args.output.stat().st_size, "字节）")


if __name__ == "__main__":
    try:
        main()
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError, RuntimeError, TimeoutError) as error:
        print("构建失败：", error, file=sys.stderr)
        sys.exit(1)
