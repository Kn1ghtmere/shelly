import difflib

from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Result

# topic -> lines. Edit this to change what `help` says.
TOPICS: dict[str, list[str]] = {
    "go": [
        "Move around your folders.",
        "  go to downloads        go up        go home        go back        cd ..",
        "  go to tools in D:      go to tools in assets in D:      go to D:",
        "  where am i             (shows the folder you're in)",
    ],
    "list": [
        "See what's in a folder. Items are numbered; numbers work until the next list or find.",
        "  list        list downloads        list in downloads        list tools in D:",
        "  more        (the next 50)          list all     (everything)",
        "  find report        find report in documents",
    ],
    "find": [
        "Search below this folder, or below the folder after 'in'. Results are numbered.",
        "  find report        find report in documents        search notes",
        "  open 2             (open item 2 from the latest list or search)",
    ],
    "make": [
        "Make folders and files.",
        "  make a folder called projects        make a folder called \"my stuff\"",
        "  make a file called notes.txt         make a file called todo.txt with \"buy milk\"",
        "  make a folder called x in documents in D:",
    ],
    "copy": [
        "Copy, cut, paste and move. Shelly never overwrites without asking.",
        "  copy notes.txt                 then:   paste      paste to downloads      paste here",
        "  copy a.txt and b.txt           (several things, joined with 'and')",
        "  cut notes.txt                  then paste: it moves",
        "  copy notes.txt to backup       move notes.txt to documents",
        "  copy report.txt in assets in D: to backup in E:",
        "If a folder is missing I'll offer to make it. If a name clashes: replace / keep both / cancel.",
    ],
    "rename": ["Change a name (not the place).", "  rename notes.txt to ideas.txt"],
    "delete": [
        "Files and folders go to the trash after I ask. Known apps can be uninstalled after confirmation.",
        "  delete old.txt        delete a.txt and b.txt        delete brave",
        "  delete app brave     (remove it from Shelly's app list, not from your PC)",
        "  uninstall brave      (use the system uninstaller)",
        "Windows system apps can't be removed or uninstalled. A matching file or folder can still be deleted.",
    ],
    "show": [
        "Open your file explorer.",
        "  show                (this folder)        show notes.txt      (with the file highlighted)",
    ],
    "open": [
        "Open apps, websites, files and folders.",
        "  open youtube        open youtube search \"ben 10\"        open youtube play rickroll",
        "  open youtube play \"outdoor boys\" volume 50",
        "Play opens the first regular video; volume changes system volume (0-100).",
        "If system volume isn't supported, I still open the video and say so.",
        "If YouTube's results can't be read, I open the search page and explain why.",
        "  open chrome search \"ben 10\"        open firefox        open notes.txt",
        "  open brave and chrome        (open both without repeating 'open')",
        "  open task-manager        open file manager        open settings",
        "Windows system apps use Windows' normal launch flow, including its UAC prompt when needed.",
        "  open youtube in brave        open youtube in brave search songs",
        "  open rythm using chrome        (a browser of your choice)",
        "  apps                (lists everything I know)",
    ],
    "add": [
        "Teach me your own apps and websites. I'll ask what kind it is and set up features like search.",
        "  add app \"C:\\Program Files\\Spotify\\spotify.exe\" as spotify",
        "  add website https://rythm.fm as rythm        remove app spotify",
        "  app settings spotify        app config spotify",
    ],
    "app": [
        "Change the browser and search choices for an app you added.",
        "  app settings spotify        app config spotify",
        "  Choose browser or other app, then choose a search engine or none.",
    ],
    "uninstall": [
        "Ask the system uninstaller to remove a known app. I always ask first.",
        "  uninstall brave        delete brave",
        "On Windows I use the app's registered uninstaller. Other systems may not support this yet.",
    ],
    "scripts": [
        "Run simple .shy files one line at a time. Blank lines and lines starting with # are skipped.",
        "  run chores.shy        run chores.shy --dry-run",
        "  shelly chores.shy    (run a script from your terminal)",
        "Confirmations show the file and line, then wait for your answer. Yes continues; no stops.",
        "Without interactive input, confirmations stop the script without acting.",
        "An update in a script always waits for confirmation.",
    ],
    "set": [
        "Save a value under a name for this Shelly session or script. Script values stay in that script.",
        '  set name to "Dani"        say Hello, {name}',
        "Use {{ for a literal opening brace. Unknown variable names are errors.",
    ],
    "wait": [
        "Pause for a number of seconds. Ctrl+C cancels the wait.",
        "  wait 5",
        "Scripts in --dry-run mode show waits without pausing.",
    ],
    "version": [
        "Show the version of Shelly that's running.",
        "  version",
    ],
    "overlay": [
        "Open a small Windows command box with a global hotkey.",
        "  shelly overlay          (foreground)",
        "  shelly overlay start    (background; CMD can be closed afterward)",
        "  shelly overlay stop",
        "  shelly overlay autostart on | off | status",
        "  shelly overlay theme frosted | mist | dim",
        "  overlay theme <name>   (from the Shelly shell or overlay box)",
        "  shelly overlay box glass | smoke | pearl",
        "  overlay box <name>     (from the Shelly shell or overlay box)",
        "Frosted is the default; mist adds a light cool haze; dim uses no screenshot.",
        "Smoke is the default box; glass refracts and pearl adds a milky frost.",
        "Inside the box, changing a theme or box hides and reopens it.",
        "CMD and Shelly shell changes are saved for the next time the box opens.",
        "Box images are captured in memory; without Pillow, smoke is a solid panel.",
        "Pillow enables frosted/mist and image-backed boxes; fallbacks use dim/smoke.",
        "npm: py -3 -m pip install Pillow (or python -m pip install Pillow).",
        "pipx: pipx inject shelly Pillow.",
        "Autostart is off by default and uses your Windows user account.",
        "Ctrl+Alt+Space shows or hides it. Enter runs a command; Esc hides or cancels a question.",
        "Results and questions appear under the box. Up and Down browse history; bye closes it.",
        "Page Up/Down scroll a page; Ctrl+Up/Down scroll a few lines. Ctrl+Home/End jump to either end.",
        "When more output is below, the overlay shows 'PgDn for more'.",
        "It keeps the current folder between commands. Only one overlay can run.",
        "Background errors are saved in ~/.shelly/overlay.log; typed commands aren't logged.",
        "The overlay and autostart aren't supported on Linux or macOS yet.",
    ],
    "update": [
        "Check npm and GitHub for newer Shelly releases. I'll ask before installing.",
        "  update          (choose from newer releases)",
        "  update latest   (confirm before installing the newest release)",
        "npm installs use npm releases; pip and pipx installs use GitHub tags.",
        "On Windows, a helper window installs npm and pipx updates after Shelly closes.",
        "An update started in the overlay closes it; the helper window reports the result.",
        "The helper checks for other Shelly processes and shows the manual command if it can't update.",
        "A local git checkout should be updated with git pull.",
        "Scripts also wait for confirmation before updating.",
    ],
    "detect": [
        "Find installed apps and save their names and executable paths.",
        "  detect apps        (safe to run again; already-known apps are skipped)",
        "  Windows: installed-program registry and Start Menu shortcuts",
        "  Linux: desktop app launchers",
        "  apps               (show the apps and detected paths Shelly knows)",
    ],
    "close": [
        "Close a program politely (it asks about unsaved work).",
        "  close notepad        close notepad and calculator",
        "I won't close explorer because Windows uses it for the desktop and taskbar.",
        "If it's still running, I ask before forcing it. If Windows denies access, I ask before its UAC prompt.",
        "Scripts never confirm these questions automatically.",
    ],
    "music": [
        "Control whatever music is playing.",
        "  music play        music pause        music next        music previous        music vol 50",
        "  volume 30        (the whole computer's volume)",
    ],
    "and": [
        "Do several things in one line.",
        "  open youtube and open spotify          (both at once)",
        "  open brave and chrome                  (known apps can share one 'open')",
        "  make a folder called x and then go to x    (one after the other; stops if one fails)",
        "'and' only splits when a command word follows it, so 'copy a and b' is one command.",
    ],
    "quotes": [
        "One word is one thing. Anything longer goes in quotes.",
        "  play rickroll        play \"outdoor boys\"        make a folder called \"my stuff\"",
        "Numbers select from the last list or search. Quote a number to use it as a name: open \"3\".",
        "  volume 50 is still a volume setting, not a list selection.",
    ],
    "in": [
        "'in' says where something is, and you can chain it from the inside out.",
        "  go to tools in assets in D:       means  D:\\assets\\tools",
        "  open youtube in brave             open youtube in brave search songs",
    ],
    "exit": ["Leave Shelly.", "  bye        goodbye        exit        quit        end"],
}

ALIASES = {
    "cd": "go", "goto": "go", "back": "go", "where": "go", "up": "go",
    "run": "scripts",
    "ls": "list", "more": "list", "all": "list",
    "search": "find",
    "settings": "app", "config": "app",
    "mkdir": "make", "folder": "make", "file": "make", "mkfile": "make", "touch": "make",
    "cut": "copy", "paste": "copy", "move": "copy", "cp": "copy", "mv": "copy", "clipboard": "copy",
    "rm": "delete", "del": "delete", "trash": "delete", "remove": "delete",
    "apps": "open", "browser": "open", "browsers": "open", "using": "open",
    "volume": "music", "vol": "music", "pause": "music", "play": "music",
    "chain": "and", "then": "and", "chaining": "and", "quote": "quotes",
    "bye": "exit", "quit": "exit", "goodbye": "exit", "end": "exit",
}

OVERVIEW = """Here's what I can do. Type  help <topic>  for examples.

  go        move around            list      see what's in a folder
  find      search files/folders   make      folders and files
  copy      copy, cut, paste, move rename    change a name
  delete    trash files / uninstall apps     open      apps, websites, files
  add       teach me an app        app       change app settings
  detect    find installed apps    close     close a program
  scripts   run simple .shy files
  set       save and use named values
  wait      pause for some seconds
  version   show the current version
  update    check for a newer version
  music     play, pause, volume    and       several commands in one line
  quotes    when to use "quotes"   in        'tools in assets in D:'

You can also just type things like:  go to downloads   /   make a folder called projects"""


@command("help", "?")
def help_command(intent: Intent) -> Result:
    if not intent.args:
        return Result.success(OVERVIEW)

    word = intent.args[0].lower()
    topic = word if word in TOPICS else ALIASES.get(word)
    if topic is None:
        guess = difflib.get_close_matches(word, [*TOPICS, *ALIASES], n=1, cutoff=0.6)
        if guess:
            topic = guess[0] if guess[0] in TOPICS else ALIASES[guess[0]]
        else:
            return Result.fail(f"I don't have help for '{word}'. Type help to see the topics.")
    return Result.success("\n".join(TOPICS[topic]))
