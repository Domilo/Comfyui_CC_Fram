#!/usr/bin/env python3
"""采集 GJJ 仓库提交历史与 README 标称节点规模的演进。"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
REPO = "guojijun/ComfyUI_GJJ_Nodes"
API = f"https://api.github.com/repos/{REPO}"


def token():
    p = subprocess.run(['git', 'credential', 'fill'], input='protocol=https\nhost=github.com\n\n',
                       text=True, capture_output=True)
    return dict(line.split('=', 1) for line in p.stdout.strip().splitlines() if '=' in line).get('password', '')


TOK = token()
HEADERS = {'Authorization': 'Bearer ' + TOK, 'Accept': 'application/vnd.github+json', 'User-Agent': 'workbuddy'}


def get(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.loads(r.read().decode('utf-8'))


def readme_node_count(sha):
    try:
        d = get(f"{API}/contents/README.md?ref={sha}")
        text = base64.b64decode(d['content']).decode('utf-8', 'replace')
        counts = [int(x) for x in re.findall(r'<summary><strong>[^<]+?（(\d+)）</strong></summary>', text)]
        return sum(counts) if counts else None
    except Exception:
        return None


def main():
    commits = get(f"{API}/commits?per_page=100")
    # 均匀采样 + 最近 3 个提交
    idxs = sorted(set(list(range(0, min(len(commits), 12), 3)) + [0, 1, 2, 15, 30, 50, 70, 95]))
    idxs = [i for i in idxs if i < len(commits)]
    history = []
    for i in idxs:
        c = commits[i]
        sha = c['sha']
        n = readme_node_count(sha)
        history.append({
            "sha": sha,
            "date": c['commit']['author']['date'],
            "message": c['commit']['message'].splitlines()[0][:120],
            "node_count": n,
        })
        print(f"  {sha[:8]} {c['commit']['author']['date'][:10]} README={n} {c['commit']['message'].splitlines()[0][:60]}")
    out = BASE / "data" / "history.json"
    out.write_text(json.dumps({
        "repo": REPO,
        "commits_fetched": len(commits),
        "latest_commit": commits[0]['sha'] if commits else "",
        "history": history,
        "recent_commits": [
            {"sha": c['sha'][:8], "date": c['commit']['author']['date'][:10],
             "message": c['commit']['message'].splitlines()[0][:120]}
            for c in commits[:30]
        ],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved", out)


if __name__ == "__main__":
    main()
