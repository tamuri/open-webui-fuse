# open-webui-fuse

Mount your Open WebUI chats as Markdown files. You can copy them out, move them between folders and delete them with ordinary file commands.

```
~/owui/
  Some unfiled chat [4ce4b8].md
  Work/
    AI assisted development/
      Local Multi-Agent Collaboration [2d77d0].md
```

| Command | Effect in Open WebUI |
|---|---|
| `ls`, `cat`, `cp` | Read-only: each file shows the conversation branch you see in the web UI |
| `mv chat.md Work/Folder/` | Moves the chat into that folder (`mv` to the root takes it out of any folder) |
| `rm chat.md` | Archives the chat (`rm -r` on a directory archives every chat in it). Restore it from Archived Chats in the web UI; it comes back unfiled, not in its old folder |

You can't edit or rename a chat, or create folders.

## Setup

Tested on Linux with FUSE 3 (`fusermount3`) and [uv](https://docs.astral.sh/uv/). 

Create an API key in Open WebUI under Settings → Account, then:

```sh
export OWUI_URL=http://localhost:3000
export OWUI_TOKEN=sk-...
mkdir -p ~/owui
./owui_fuse.py ~/owui
```

It runs in the foreground. To unmount, press Ctrl-C or run `fusermount3 -u ~/owui`. Changes made in the web UI show up within about 5 seconds. 

