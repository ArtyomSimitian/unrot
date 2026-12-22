# How to label a README block

unrot runs a README the way a brand-new user would. Your label says what **should** happen to a code block, judged by a careful person who reads the README from top to bottom. Don't guess what a program would do with it.

Read the whole README first. A block only makes sense with the text around it.

## The machine

The new user has a fresh Ubuntu 24.04 machine with internet access. It has git, curl, a compiler, Python 3.12 with pip, Node with npm, Go and Rust. They are a normal user with `sudo`. There is no GPU, no Docker, no screen, no account and no API key. The project's repo is already on the machine, and the shell starts inside it unless the README says to clone it.

## The four labels

| Label | Meaning |
|---|---|
| `run` | The reader is meant to run these commands, and this machine can. It doesn't matter whether you think they'd succeed. |
| `background` | Same, but the last command keeps running until stopped, such as a web server that later steps use. |
| `couldn't-verify` | The reader is meant to run it, but it needs something this machine doesn't have. |
| `skip` | The reader isn't meant to run it here. |

## Reasons

Give one reason with `couldn't-verify`:

- `placeholder`: the reader must put in a value of their own, such as a key, a path, a name or a URL.
- `secret`: it needs an account, a login or an API key.
- `gpu`: it needs a GPU or CUDA.
- `docker`: it needs Docker.
- `your-file`: it uses a file the reader is meant to write or bring. If the file seems to be part of the repo, it isn't this.
- `other`: anything else this machine lacks. Say what in the note.

If several fit, pick the one that stops the reader first.

Give one reason with `skip`:

- `not-commands`: output, code in another language, a file tree, a config file, a citation, help text.
- `other-os`: only for macOS, Windows or a Linux that isn't Ubuntu or Debian.
- `alternative`: another way to do something an earlier block already did, such as installing the same package with a different tool. The first way this machine can do counts as the one the reader follows.
- `illustrative`: it looks like commands, but only shows syntax or a fragment.
- `other`: say what in the note.

## Cases that need care

- **A block with several commands** gets one label. If some lines can run and a later line needs something missing, the label is `couldn't-verify`.
- **Lines for several systems in one block:** if at least one line is for Ubuntu, label the block by that line.
- **Optional steps, upgrades and steps for contributors** are still meant to be run by someone, so label them like any other step.
- **A tool the README never installs** is not a reason for `couldn't-verify`. The reader would try it, so it's `run`. Docker is the one exception.
- **Two options where the first can't run here,** such as Homebrew and then pip: the first is `other-os` and the second is `run`.
- **Commands with output shown below them** in the same block are commands.
- **Several ways to install or run the project:** pip, npm, cargo, go and apt work on this machine from the start. uv, pipx, poetry and conda only do once the README has installed them. The reader follows the first way that works, and every other way is `alternative`, also when it is from source, from git or with Docker. If no way works, the first one is `run`, or `docker` if it is Docker.
- **Usage syntax** (`tool [options] <file>`) that is followed by or stands for real commands is `illustrative`. A real command with one value to fill in is `placeholder`.
- **A command that works on the reader's own project or files** is `your-file`, also when it doesn't name the file.
- **Not sure?** Pick the best label and set `unsure` to true, with a note.
