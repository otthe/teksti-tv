# Teksti-TV

Yle Teksti-TV in your terminal, with pictures, links, mouse support and a section list.
Works on Linux, macOS and Windows.

![Tekstitv logo](images/tekstitv.png)

## Install

Needs Python 3.9 or newer. No other packages.

**Linux and macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/otthe/teksti-tv/main/install.sh | sh
```

**Windows 10 and 11** (in PowerShell)

```powershell
irm https://raw.githubusercontent.com/otthe/teksti-tv/main/install.ps1 | iex
```

If Python is missing, the Windows installer offers to install it with `winget`.
The Linux and macOS installer tells you how to get it.

Run the same command again to update.

| | Linux and macOS | Windows |
|---|---|---|
| Installed to | `~/.local/bin/tekstitv` | `%LOCALAPPDATA%\Programs\tekstitv` |
| Changes your PATH | No, prints the line to add if needed | Yes, adds the folder to your user PATH |
| Install elsewhere | `curl … \| TEKSTITV_DIR="$HOME/bin" sh` | `$env:TEKSTITV_DIR = 'C:\Tools\tekstitv'` first |
| Uninstall | `rm ~/.local/bin/tekstitv` | Delete the folder, and remove it from your PATH |
<!-- 
You can also skip the installer: download `tekstitv.py` and run `python3 tekstitv.py`
(`py tekstitv.py` on Windows). -->

### Manual install from GitHub

Download the project with Git and run it directly:

```sh
git clone https://github.com/otthe/teksti-tv.git
cd teksti-tv
python3 tekstitv.py
```

On Windows, use `py tekstitv.py` as the last line.

Without Git, choose **Code → Download ZIP** on the GitHub page, extract it and run
the same file.

To start it with just `tekstitv` on Linux or macOS, run this in the project folder:

```sh
mkdir -p ~/.local/bin
ln -sf "$PWD/tekstitv.py" ~/.local/bin/tekstitv
```

`~/.local/bin` needs to be on your PATH, and the project folder has to stay where it is.

To update, run `git pull` in the project folder.

## Use

```sh
tekstitv            # front page, 100
tekstitv 201        # sports
tekstitv 100/2      # page 100, subpage 2
tekstitv 400 -t     # print as plain text and exit
tekstitv --help     # all options
```

| Key | Action |
|---|---|
| `0-9` | Type a page number |
| `←` `→` | Previous or next page |
| `↑` `↓` | Previous or next subpage |
| `s` | Choose a section with `↑` `↓`, then `Enter` |
| `Tab`, `Enter` | Select a link, open it |
| Mouse | Click a page number or section |
| `b` `f` | Back, forward |
| `i` | Front page |
| `r` | Reload |
| `d` | Save the page as a PNG in your Pictures folder |
| `a` | Rotate subpages automatically |
| `m` | Picture or text mode |
| `w` | Wide text mode |
| `p` | Show or hide the section list |
| `?` | Help |
| `q` | Quit |

The section list needs a window at least 72 columns wide. To change the sections,
edit `SECTIONS` near the top of the installed file. Updating replaces your changes.

## Pictures

Terminals with Kitty graphics, iTerm2 images or Sixel show Yle's original page image.
Examples are Kitty, Ghostty, WezTerm, Konsole, foot, iTerm2 and Windows Terminal 1.22 or newer.
Other terminals get a text version with the same colours and block graphics.

## Problems

- **Empty boxes instead of graphics:** the font lacks teletext block characters.
  Use a terminal with picture support, or another font.
- **"Python can't verify Yle's certificate" on a Mac:** if Python came from python.org,
  run `Install Certificates.command` in its folder under Applications.
- **Git Bash on Windows prints one page and exits:** use Windows Terminal or PowerShell.

## Note

This is an unofficial viewer, not made or endorsed by Yle. The content belongs to Yle.
It reads the same undocumented address as Yle's own Teksti-TV page, so it may stop
working if Yle changes that page.
