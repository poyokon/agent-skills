#!/usr/bin/env python3
"""Zero-dependency GitHub Actions workflow security policy checker."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"

PINNED_ACTION = re.compile(r"^[^@\s]+/[^@\s]+@[0-9a-f]{40}$", re.IGNORECASE)
PINNED_DOCKER = re.compile(r"^docker://.+@sha256:[0-9a-f]{64}$", re.IGNORECASE)


def strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx].rstrip()
    return line.rstrip()


def unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def check_reference(reference: str, context: str, problems: list[str]) -> None:
    if not reference or reference.startswith("./"):
        return
    if reference.startswith("docker://"):
        if not PINNED_DOCKER.fullmatch(reference):
            problems.append(
                f"{context}: pin external Docker actions to an image digest"
            )
    elif not PINNED_ACTION.fullmatch(reference):
        problems.append(
            f"{context}: pin external actions and workflows to a full commit SHA"
        )
    if reference.lower().startswith("actions/upload-artifact@"):
        problems.append(f"{context}: downloadable Actions artifacts are disabled")


def extract_block(lines: list[str], start_idx: int, parent_indent: int) -> list[str]:
    block: list[str] = []
    for line in lines[start_idx + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= parent_indent:
            break
        block.append(line)
    return block


def parse_env_block(block: list[str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in block:
        cleaned = strip_comment(line).strip()
        if ":" not in cleaned:
            continue
        k, _, v = cleaned.partition(":")
        env[k.strip()] = unquote(v)
    return env


def check_workflow_text(text: str, label: str) -> list[str]:
    problems: list[str] = []
    lines = text.splitlines()

    top_perm_idx = next(
        (i for i, line in enumerate(lines) if strip_comment(line) == "permissions:"),
        None,
    )
    if top_perm_idx is None:
        problems.append(f"{label}: use contents: read as the workflow default")
    else:
        perm_block = [
            strip_comment(line).strip()
            for line in extract_block(lines, top_perm_idx, 0)
            if strip_comment(line).strip()
        ]
        if perm_block != ["contents: read"]:
            problems.append(f"{label}: use contents: read as the workflow default")

    workflow_env: dict[str, str] = {}
    for i, line in enumerate(lines):
        if strip_comment(line) == "env:":
            workflow_env.update(parse_env_block(extract_block(lines, i, 0)))

    jobs_idx = next(
        (i for i, line in enumerate(lines) if strip_comment(line) == "jobs:"),
        None,
    )
    if jobs_idx is None:
        problems.append(f"{label}: missing jobs section")
        return problems

    job_lines = extract_block(lines, jobs_idx, 0)
    if not job_lines:
        problems.append(f"{label}: empty jobs section")
        return problems

    job_indent = len(job_lines[0]) - len(job_lines[0].lstrip(" "))
    job_starts: list[tuple[str, int]] = []
    for idx, line in enumerate(job_lines):
        cleaned = strip_comment(line)
        if not cleaned.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == job_indent and cleaned.rstrip().endswith(":"):
            job_starts.append((cleaned.strip()[:-1], idx))

    for pos, (job_name, start) in enumerate(job_starts):
        end = job_starts[pos + 1][1] if pos + 1 < len(job_starts) else len(job_lines)
        body = job_lines[start + 1 : end]
        context = f"{label}: jobs.{job_name}"

        job_env = dict(workflow_env)
        steps_start: int | None = None
        steps_indent = 0
        for i, line in enumerate(body):
            cleaned = strip_comment(line)
            if not cleaned.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            stripped = cleaned.strip()
            if indent == job_indent + 2:
                if stripped.startswith("permissions:"):
                    val = stripped.partition(":")[2].strip()
                    if val:
                        problems.append(
                            f"{context}: declare job permissions individually"
                        )
                elif stripped.startswith("runs-on:"):
                    runner = unquote(stripped.partition(":")[2])
                    if runner != "ubuntu-24.04":
                        problems.append(f"{context}: use the ubuntu-24.04 runner")
                elif stripped.startswith("uses:"):
                    check_reference(
                        unquote(stripped.partition(":")[2]), context, problems
                    )
                elif stripped == "env:":
                    job_env.update(parse_env_block(extract_block(body, i, indent)))
                elif stripped == "steps:":
                    steps_start = i
                    steps_indent = indent

        if steps_start is None:
            continue

        step_block = extract_block(body, steps_start, steps_indent)
        step_chunks: list[list[str]] = []
        step_item_indent: int | None = None
        for line in step_block:
            cleaned = strip_comment(line)
            if not cleaned.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            if step_item_indent is None:
                step_item_indent = indent
            if indent == step_item_indent and cleaned.lstrip().startswith("- "):
                step_chunks.append([line])
            elif step_chunks:
                step_chunks[-1].append(line)

        for s_idx, chunk in enumerate(step_chunks):
            step_ctx = f"{context}.steps[{s_idx}]"
            ref = ""
            persist_false = False
            step_env = dict(job_env)
            for c_idx, line in enumerate(chunk):
                cleaned = strip_comment(line).strip()
                item_line = (
                    cleaned[2:].strip()
                    if c_idx == 0 and cleaned.startswith("- ")
                    else cleaned
                )
                if item_line.startswith("uses:"):
                    ref = unquote(item_line.partition(":")[2])
                elif item_line.startswith("persist-credentials:"):
                    if unquote(item_line.partition(":")[2]).lower() == "false":
                        persist_false = True
                elif item_line == "env:":
                    env_indent = len(line) - len(line.lstrip(" "))
                    step_env.update(
                        parse_env_block(extract_block(chunk, c_idx, env_indent))
                    )

            if not ref:
                continue
            check_reference(ref, step_ctx, problems)
            action = ref.split("@", 1)[0].lower()
            if action == "actions/checkout" and not persist_false:
                problems.append(f"{step_ctx}: disable checkout credential persistence")
            if (
                action == "docker/build-push-action"
                and step_env.get("DOCKER_BUILD_RECORD_UPLOAD") != "false"
            ):
                problems.append(f"{step_ctx}: disable Docker build record upload")

    return problems


def check_all(workflows_dir: Path = WORKFLOWS_DIR) -> list[str]:
    paths = sorted([*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")])
    if not paths:
        return ["No workflows found"]
    problems: list[str] = []
    for path in paths:
        problems.extend(
            check_workflow_text(path.read_text(encoding="utf-8"), str(path))
        )
    return problems


def main() -> int:
    problems = check_all()
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
