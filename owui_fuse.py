#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["mfusepy", "requests"]
# ///
"""Mount Open WebUI chats as Markdown files. mv between directories moves a chat
to that folder, rm archives it, and nothing else can be changed.

Usage: OWUI_URL=... OWUI_TOKEN=... ./owui_fuse.py MOUNTPOINT
"""

import errno
import json
import os
import stat
import sys
import time
from datetime import datetime

import requests
from mfusepy import FUSE, FuseOSError, Operations

CACHE_SECONDS = 5
TIMEOUT_SECONDS = 10  # the mount is single-threaded, so a hung request blocks every caller


class Api:
    def __init__(self, url, token):
        self.url = url.rstrip("/")
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def _request(self, method, path, **kwargs):
        """All HTTP goes through here: any network or HTTP error becomes EIO for the caller."""
        try:
            r = self.s.request(method, self.url + path, timeout=TIMEOUT_SECONDS, **kwargs)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            print(f"owui_fuse: {method} {path} failed: {e}", file=sys.stderr)
            raise FuseOSError(errno.EIO)

    def _get(self, path, **params):
        return self._request("GET", path, params=params).json()

    def _paged(self, path):
        page = 1
        while items := self._get(path, page=page):
            yield from items
            page += 1

    def folders(self):
        return self._get("/api/v1/folders/")

    def chats(self, folder_id=None):
        """Chat summaries directly in a folder, or unfiled chats if folder_id is None."""
        if folder_id is None:
            return list(self._paged("/api/v1/chats/"))
        return list(self._paged(f"/api/v1/chats/folder/{folder_id}/list"))

    def chat(self, chat_id):
        return self._get(f"/api/v1/chats/{chat_id}")

    def move(self, chat_id, folder_id):
        self._request("POST", f"/api/v1/chats/{chat_id}/folder", json={"folder_id": folder_id})

    def archive(self, chat_id):
        """Toggles archived. Archived chats are never listed, so from here it only archives."""
        self._request("POST", f"/api/v1/chats/{chat_id}/archive")


def clean(name):
    return name.replace("/", "_").strip() or "untitled"


def chat_filename(c):
    return f"{clean(c['title'])} [{c['id'][:6]}].md"


def yaml_str(s):
    """A JSON string is a valid YAML string, so this quotes ':', '"', '#' etc. safely."""
    return json.dumps(s, ensure_ascii=False)


def yaml_list(key, items):
    if not items:
        return [f"{key}: []"]
    return [f"{key}:", *(f"  - {yaml_str(i)}" for i in items)]


def render(chat):
    """Markdown of the branch currently shown in the UI."""
    history = chat["chat"].get("history", {})
    messages = history.get("messages", {})
    branch = []
    msg_id = history.get("currentId")
    while msg_id in messages:
        branch.append(messages[msg_id])
        msg_id = messages[msg_id].get("parentId")
    branch.reverse()

    out = [
        "---",
        f"title: {yaml_str(chat['title'])}",
        f"created: {datetime.fromtimestamp(chat['created_at']).isoformat(timespec='minutes')}",
        *yaml_list("models", chat["chat"].get("models")),
        *yaml_list("tags", (chat.get("meta") or {}).get("tags")),
        "---",
        "",
        f"# {chat['title']}",
        "",
    ]
    for m in branch:
        if m.get("role") == "user":
            out.append("## User")
        else:
            out.append(f"## Assistant ({m.get('model', '')})")
        out += ["", m.get("content") or "", ""]
    return "\n".join(out).encode()


class ChatFS(Operations):
    use_ns = True  # st_*time in nanoseconds; silences mfusepy's DeprecationWarning at startup

    def __init__(self, api):
        self.api = api
        self.dirs = {}  # path -> folder_id (None for root)
        self.files = {}  # path -> chat summary
        self.loaded_at = 0
        self.rendered = {}  # chat_id -> (updated_at, bytes)

    def tree(self):
        if time.time() - self.loaded_at < CACHE_SECONDS:
            return
        folders = {f["id"]: f for f in self.api.folders()}

        def folder_path(fid):
            f = folders[fid]
            parent = folder_path(f["parent_id"]) if f.get("parent_id") in folders else ""
            return f"{parent}/{clean(f['name'])}"

        dirs = {"/": None}
        for fid in folders:
            dirs[folder_path(fid)] = fid
        files = {}
        for path, fid in dirs.items():
            for c in self.api.chats(fid):
                files[os.path.join(path, chat_filename(c))] = c
        self.dirs, self.files, self.loaded_at = dirs, files, time.time()

    def content(self, path):
        c = self.files[path]
        cached = self.rendered.get(c["id"])
        if not cached or cached[0] != c["updated_at"]:
            cached = (c["updated_at"], render(self.api.chat(c["id"])))
            self.rendered[c["id"]] = cached
        return cached[1]

    def getattr(self, path, fh=None):
        self.tree()
        base = {"st_uid": os.getuid(), "st_gid": os.getgid()}
        if path in self.dirs:
            return base | {"st_mode": stat.S_IFDIR | 0o555, "st_nlink": 2}
        if path in self.files:
            c = self.files[path]
            t = c["updated_at"] * 10**9
            return base | {
                "st_mode": stat.S_IFREG | 0o444,
                "st_nlink": 1,
                "st_size": len(self.content(path)),
                "st_mtime": t,
                "st_ctime": t,
                "st_atime": t,
            }
        raise FuseOSError(errno.ENOENT)

    def readdir(self, path, fh):
        self.tree()
        if path not in self.dirs:
            raise FuseOSError(errno.ENOENT)
        children = [p for p in [*self.dirs, *self.files] if p != "/" and os.path.dirname(p) == path]
        return [".", "..", *(os.path.basename(p) for p in children)]

    def read(self, path, size, offset, fh):
        self.tree()
        if path not in self.files:
            raise FuseOSError(errno.ENOENT)
        return self.content(path)[offset : offset + size]

    def rename(self, old, new):
        """Moving a chat to another directory moves it to that folder. Nothing else is allowed."""
        self.tree()
        src, dst = os.path.dirname(old), os.path.dirname(new)
        if old not in self.files or dst not in self.dirs or src == dst:
            raise FuseOSError(errno.EPERM)
        self.api.move(self.files[old]["id"], self.dirs[dst])
        self.loaded_at = 0

    def unlink(self, path):
        self.tree()
        if path not in self.files:
            raise FuseOSError(errno.ENOENT)
        self.api.archive(self.files[path]["id"])
        self.loaded_at = 0

    def _readonly(self, *args, **kwargs):
        raise FuseOSError(errno.EROFS)

    chmod = chown = create = mkdir = rmdir = truncate = utimens = write = _readonly


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    api = Api(os.environ["OWUI_URL"], os.environ["OWUI_TOKEN"])
    FUSE(ChatFS(api), sys.argv[1], foreground=True, nothreads=True)


if __name__ == "__main__":
    main()
