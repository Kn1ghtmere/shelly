# Shelly

Shelly is a small command-line shell where I type plain English to use my PC. I
made it so beginners can get things done without a mouse, with the kind of
terminal feel you see in a 2000s hacker movie.

## Install

### npm

With Node.js 16 or newer and Python 3.11 or newer installed, run:

    npm install --global @kn1ghtmere/shelly
    shelly

### Python

Shelly needs Python 3.11 or newer. Install it from this project with:

    python -m pip install "git+https://github.com/Kn1ghtmere/shelly.git"
    shelly

### pipx

You can also install Shelly in its own Python environment with pipx. On Fedora,
I install pipx and Git with:

    sudo dnf install pipx git

On Ubuntu or Debian, I use:

    sudo apt install pipx git

On other systems, I follow the
[pipx installation steps](https://pipx.pypa.io/stable/installation/) and make
sure Git is installed. Then I run:

    pipx ensurepath
    pipx install "git+https://github.com/Kn1ghtmere/shelly.git"
    shelly

To run a local checkout instead:

    python -m shelly

## Uninstall

On Windows, turn off overlay autostart before uninstalling Shelly:

    shelly overlay autostart off

Then use the uninstall command for the installation type:

    npm uninstall --global @kn1ghtmere/shelly
    python -m pip uninstall shelly
    pipx uninstall shelly

## Try it

    open youtube search "lofi music"
    open youtube play "outdoor boys" volume 50
    open brave and chrome
    open task-manager
    open file manager
    open settings
    close notepad
    list
    find report in documents
    open 2
    delete notes.txt

`list` and `find` number their results. A number like `2` refers to that item
in the latest list or search. `delete` asks before moving files to the trash.
For a known app, `uninstall brave` asks before using the Windows uninstaller.
`delete app brave` only removes an app you added from Shelly's list.
YouTube `play` opens the first regular video it can read from the results. If
the results can't be read, it opens the search page instead and says why.
The optional `volume` is from 0 to 100 and changes system volume. If system
volume isn't supported, it still opens the video and tells me.
On Windows Shelly tries to bring a uniquely matched app or browser window
forward, restoring it if minimised. Windows can block focus changes, and Shelly
won't guess when several matching windows exist or an app doesn't expose a
matchable executable. macOS and Linux keep their existing behaviour.

## Quotes

One unquoted word is one thing. Put multiword names and searches in quotes:

    make a folder called "my stuff"
    open youtube search "outdoor boys"

Quote a number to use it as a file or folder name, such as `open "3"`. Without
quotes, a number selects an item from the latest list or search. `volume 50`
still sets the volume; it is not a list selection.

You can add your own apps with `add app "path" as name`, then change the
browser and search choices with `app settings name`. Type `help` inside Shelly
for more examples.

On Windows I also include Task Manager, File Explorer, Settings, Control Panel,
Notepad, Calculator, Paint, Command Prompt, PowerShell, Snipping Tool, Registry
Editor and Device Manager. I open these through Windows, so it can show its
usual UAC prompt when an app needs permission. I won't uninstall or remove
these built-ins, and `close explorer` won't close the desktop or taskbar.
When I close an app, I check that its process actually exited. If it stays
running, I ask before forcing it; if Windows denies access, I ask before
starting only the close command through the normal UAC prompt.

## Updating

Type `version` to see which version I'm running. `update` checks npm and
GitHub for newer releases and asks before installing one. `update latest`
chooses the newest available version but still asks me to confirm.

The update source depends on how Shelly was installed: npm installs use npm
releases, while pip and pipx installs use GitHub tags. If I'm running from a
git checkout, I use `git pull`. On Windows, after I confirm, Shelly opens a
helper window, closes itself, and installs the chosen version after its other
processes have closed. This also works when I run the overlay in the
background: it closes, and the helper window shows the install result. The
helper shows progress and stays open until I press a key. If it can't start or
install the update, it prints the command I can run myself. I reopen Shelly
when the helper says the update is done.

An update in a script still waits for my confirmation.

## Windows overlay

I can start the small command box with:

    shelly overlay

That runs in the current terminal. To let me close CMD while the overlay keeps
running, I use:

    shelly overlay start
    shelly overlay stop
    shelly overlay autostart on
    shelly overlay autostart status
    shelly overlay autostart off
    shelly overlay theme frosted
    shelly overlay theme mist
    shelly overlay theme dim
    shelly overlay box glass
    shelly overlay box smoke
    shelly overlay box pearl

From the Shelly shell or the overlay itself, I can also run
`overlay theme mist` or `overlay box glass`. Inside the overlay, either command
hides and reopens the box with the new setting; from CMD or the Shelly shell,
the command only saves it for the next time the box opens.

`start` waits until Shelly has registered Ctrl+Alt+Space before it reports
success. Shelly only allows one overlay at a time. Background errors go to
`~/.shelly/overlay.log`; commands I type are not written to the log.
Autostart is off by default. On Windows, `autostart on` starts the background
overlay when I sign in, using only my current user's Run registry entry.
`status` warns if a saved executable or package path no longer exists. The
autostart setting continues to work after npm and pipx updates.

The default `frosted` theme captures the current monitor in memory, applies a
soft blur and darkening, then shows a centered, square-cornered Segoe UI command
box with a dark panel. `mist` keeps shapes and colors recognizable with a very
light blur and cool haze. `dim` uses a translucent black backdrop without a
screenshot. The choice is remembered.
Frosted and mist need the optional Pillow dependency; if Pillow is missing or
screen capture fails, Shelly falls back to dim and explains how to enable them:

    # npm install
    py -3 -m pip install Pillow
    # or, if Shelly uses the "python" launcher
    python -m pip install Pillow

    # pipx install
    pipx inject shelly Pillow

Python package installs can use `pip install "shelly[frosted]"`.

The separate box style defaults to `smoke`, a dark, see-through panel. `glass`
adds edge refraction and a bright outline; `pearl` uses a milky frost and
shadowed white text. This style is separate from the backdrop theme: Shelly
captures the box area once per opening and keeps the image in memory only,
even when the backdrop theme is `dim`. These image-backed styles need Pillow;
if Pillow or screen capture is unavailable, Shelly uses a solid smoke panel
instead.

Press Ctrl+Alt+Space to show or hide it, or Esc to hide it or cancel a
question. Enter runs a command; results and questions appear below the box.
Up and Down browse command history. Page Up and Page Down scroll a page; Ctrl+Up
and Ctrl+Down scroll a few lines, and Ctrl+Home and Ctrl+End jump to either end.
The box stays focused while I scroll, and it shows `PgDn for more` when there's
more output below. A successful `open` hides the box, and `bye` closes the
overlay. It keeps my current folder between commands. Shelly tells me if
another app already uses the hotkey. The overlay and its autostart aren't
supported on Linux or macOS yet.

## Variables

I can save a value and use it in later commands:

    set name to "Dani Bhoi"
    say Hello, {name}

Quotes keep a value with spaces together. Use `{{` when I want a literal
opening brace. An unknown variable name is an error. Values I set in a script
stay in that script and do not change my shell variables.

## Scripts

I can run a `.shy` file one command at a time:

    # chores.shy
    set folder to "my stuff"
    make a folder called {folder}
    wait 5
    list
    find report in documents

Run it in Shelly with `run chores.shy`, or from your terminal with
`shelly chores.shy`. Add `--dry-run` to see the non-comment lines without
running them. Scripts stop at the first error. If a command needs confirmation,
Shelly shows the file, line and question, then waits for my answer. Yes does the
action and continues; no stops the script. Without interactive input, Shelly
stops at the confirmation without acting.
Use `wait 5` to pause for five seconds; Ctrl+C cancels it. A dry run prints
the wait command without pausing.
