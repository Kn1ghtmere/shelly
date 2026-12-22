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

To run a local checkout instead:

    python -m shelly

## Try it

    open youtube search "lofi music"
    open brave and chrome
    list
    find report in documents
    open 2
    delete notes.txt

`list` and `find` number their results. A number like `2` refers to that item
in the latest list or search. `delete` asks before moving files to the trash.
For a known app, `uninstall brave` asks before using the Windows uninstaller.
`delete app brave` only removes an app you added from Shelly's list.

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
