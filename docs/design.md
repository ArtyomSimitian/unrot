# unrot design

Status: accepted Dec 20, 2026; last updated Dec 23, 2026.

## 1. What unrot is

unrot runs a project's README the way a brand-new user would, with no
annotations, and tells you which steps are broken.

```
uvx unrot run .            # run the README in a fresh container
uvx unrot plan .           # show what would run, what would be skipped, and why
```

It reads the README's shell blocks, decides which ones are meant to be run,
runs them in order in one persistent shell inside a fresh Docker container,
and reports a verdict for each block, pointing at the exact README line.

The launch is not the tool alone. It is a study: unrot run on the READMEs of
500 popular Python repos on GitHub, published as the share that fails on a fresh
machine, without naming projects, plus a few fix PRs.

### Why this and not an existing tool

From the teardown (Dec 20, 2026):

- **Docci** runs every `bash`/`sh` block blindly on the host. No
  classification, no container, no comparison against shown output.
- **Doc Detective** detects shell blocks but skips them as unsafe by default,
  runs each in a fresh process (state is lost), and needs authored specs for
  anything serious.
- **docrot** is zero-config but static only. It never executes anything.

Nobody runs an unannotated README in one persistent shell, safely, and
explains every block it skipped. That is the gap unrot fills.

## 2. Goals and non-goals

Goals for the MVP:

1. **Zero-config.** Works on a README nobody prepared for it.
2. **Explainable.** Every block gets a verdict and a reason. `plan` shows the
   decisions before anything runs.
3. **Credible at scale.** Deterministic, cheap and reproducible enough to run on
   500 repos and publish the numbers without embarrassing false positives.
4. **Lightweight.** Small codebase, one Docker image, no LLM needed (an
   optional one can take a second look, 3.6).

Non-goals for the MVP:

- Screenshots (wedge C). Doc Detective already does it; cut until after launch.
- Docs other than the README (`docs/*.md`). The parser will accept any
  markdown file, but the study and defaults only look at the README.
- Non-shell blocks (Python snippets, config files). Treated as illustrative.
- A "docs look wrong vs code looks wrong" hint. Deferred until after the study
  shows which failure types are common.
- Windows or macOS instructions. Linux only, inside the container.

## 3. Pipeline

```
README.md
  -> Parser    markdown -> code blocks (text, fence info, line numbers, nearby prose)
  -> Planner   each block -> run / background / couldn't-verify / skip, with a reason
  -> Runner    one container, one persistent bash, block by block, with timeouts
  -> Checker   exit code always; shown output when the README shows it
  -> Reporter  terminal table, JSON, GitHub annotations on README lines
```

Each stage is a plain function over plain data (dataclasses), so each can be
tested alone and the study can cache stage outputs.

### 3.1 Parser

Input: a markdown file. Output: a list of `Block(index, lang, info, text,
start_line, end_line, prose_before, headings, heading_levels, directive,
indented, summary)`.

- Use a real CommonMark parser (`markdown-it-py`), not regexes. Fences inside
  lists, indented fences, `~~~` fences and HTML comments all break regex
  parsers, and line numbers must be exact.
- Keep the fence info string (`bash`, `console`, `sh {.copy}`) and the
  paragraph just before the block. The planner uses both.
- A `<pre lang="bash">` is a block like a fence with that language; its tags
  are dropped and `&amp;` is read as `&`. Without a language it is as often a
  drawing or a citation, so it isn't one.
- Parse HTML comments right before a block (`<!-- unrot: skip -->`) and attach
  them to that block as overrides. Only blank lines, or HTML that only opens
  tags (`<details><summary>On macOS</summary>`), may come between; a closing
  tag such as `</details>`, `<hr>` or other text ends the comment's reach, and
  that of a `<summary>`'s text. The colon may be missing (`<!-- unrot skip "why" -->`) or a dash too many
  (`<!--- unrot: skip --->`), and a note names a comment that no block gets.
- Each block keeps the `<summary>` of every `<details>` around it: it says for whom all the blocks in
  there are, not only the first. The tags may also be in a line of text (`Get the installer.</details>`).
  Headings in a `<details>` end with it, as on the page. One that it has on the same level as the heading
  above it ends that section, too: what follows both is seldom still about "Windows".
- What a browser hides isn't there: below a `<div>` and `<!-- old way:`, a blank line ends the HTML for
  Markdown, but the comment goes on up to its `-->`.
- The `[!NOTE]` of a box isn't part of the text below it.
- Heading text is cut at 500 characters: each block under it carries a copy.

Likely source of bugs: line numbers for fences nested in list items, and
blocks with Windows line endings. Both need fixture tests.

### 3.2 Planner (block classifier)

Decided: **deterministic rules first**. An LLM is optional and only for blocks
the rules can't decide. The planner uses rules only; what was built is a second
look after the run (3.6).

Each block gets one action and one reason:

| Action | Meaning |
|---|---|
| `run` | Run it in the shell and check it |
| `background` | Start it, wait until ready, keep going (dev servers) |
| `skip` | Don't run, and no verdict; reason says why (not shell, illustrative, output, other OS, other shell, ...) |
| `couldn't-verify` | Run only the commands before the one that can't run here, if any; it counts toward the README's verdict (placeholder, secret, GPU, ...) |

Rules run in order; the first match wins, and the match is the reason:

1. Override from config or HTML comment.
2. Language: `bash`, `sh`, `shell`, `zsh`, `console`, `shell-session` are
   candidates. Untagged fences, 4-space indented blocks and console fences
   without prompts are candidates only if every command in them looks like
   one (`commands.py`): it starts with a well-known command, a path to a
   program, or a name the README itself shows to be a command (its
   shell-tagged blocks run it, or it installs a package of that name), and
   its next words aren't those of a sentence, a version list or a config
   line. A command of the repo's own counts too when it's asked for help
   (`demo --help`). A first line with a `$ ` prompt is proof enough. Otherwise they are
   skipped as `no language tag, not commands` (or `indented block`, `no
   prompts`), and so is an untagged block of nothing but package names below a text that says to add them to
   a `requirements.txt`, `pyproject.toml`, `Pipfile`, `setup.py` or `setup.cfg`. An output fence (3.4) right after a runnable block stays one
   unless its lead-in says otherwise (`Then run:`), the block above is an
   installer, or it uses a well-known command. Everything else is skipped as
   `not shell` (`other OS` for PowerShell and batch files, `other shell` for fish and the like), unless it is nothing but `pip install x` and the like, which no
   other language has, or starts with `$ pip install x`. A shell-tagged fence runs unless its first line can't be a
   command and no other line is a well-known one: a label or YAML key
   (`Passed checks: 1`), a list of options, a file tree (also one drawn by indents alone, below `~/.config/demo/`), a line with no
   letters, a citation, or an image name with its registry or owner on its own
   (`ghcr.io/me/app:1.0`), a URL or JSON, a line for a `requirements.txt` (`x==1.0`, `x @ https://...`), or
   a value that bash sets (`"$OSTYPE"`) -> `tagged bash, not commands`. So is one whose first line says that it is
   for something else than a shell (`#!/usr/bin/env bats`), a block of
   nothing but table rows (three or more, with the same columns and wide gaps: `commands.is_table`), and one
   without a well-known command, one of the README's or a call (`java -jar x.jar`) below a text that only says "Output:", or
   that ends in "should look like:" if a line can't be a command (`├─ x`, `[-] x`). It is also skipped
   if from its first command on it only shows
   syntax -> `usage syntax`: a bracketed word that isn't an option (`tool
   [options] FILE`, `tool [+I x ...]`), a choice (`<s | m | l>`, `--size s|m|l`, `--in [folder]|[file]`), or a blank for the command
   itself (`<command> | tool`), or a menu: every line starts with the same program (not one that
   everyone has, such as `make`) and has a
   description without `#` in a column that most lines share (`demo add NAME   Add one to the list`;
   `commands.is_menu`). `[--flag]` alone doesn't count, and neither
   does a command with something to fill in (`path/to/x`, `<your-file>`):
   that is a real command, `couldn't-verify` by rule 5. Commands for an AI
   assistant (`/plugin install x`, `/seo:audit`: a first word with one slash,
   at its start) are left out, or the block is skipped if it has nothing
   else -> `typed in an AI assistant`.
   So is what the reader types in a program that a command above it in the block starts, as its prompt shows
   (`demo> list` and `demo:/home> cd x` below `demo shell`), up to the block's end -> `typed in the program above`.
   Not `demo> out.txt`, which writes a file.
   A note between commands that lacks its `#` (`OR`, `or from a clone:`, `// with pip`) is made a comment.
   What a command prints, below it in a shell-tagged fence without prompts, is left out
   (`not a command`), each line of it, up to what may be a command, a comment or a blank line: it
   starts with a symbol (`┏━━`, `✅`), a label (`Options:`, `Query: x`), `[INFO]`, a rule of dashes or a table's
   titles above one, is nothing but a number or JSON (`42`, `[10, 20]`), or
   is a sentence (`Running init!`, `Then set it up`, but not `Rscript run.R`). What could be a command
   runs, also right below such a line: `config done`, `Task default`, `Pip install x`, and whatever starts
   with a program of the repo. If it isn't one, the block doesn't pass. The output isn't compared with
   what the command really prints. So is a line for a crontab (`0 3 * * * demo run`, `@daily demo run`).
   A shell-tagged block that is all lines of a Dockerfile, from its `FROM` on, of a crontab, or SQL with a `;`
   after each statement is skipped as `not commands`; with any other line in it, it runs. So is a block that is
   Python as a whole (`ast` can read it, and it imports something or has a function or a class), a compiler's
   `x.c:60:10: error`, and a drawing of letters. What no shell can take for a command is left out wherever it is:
   a tag or the section of a settings file (`[run] x`, `[models]` with the `a = 1` below it; not `[uv] pip install x`),
   `import x`, `from x import y` and `f(x)` with the Python right below them, and a first word with letters beyond
   ASCII (`安装依赖：`; not `./启动.sh`, nor `安装: pip install x`, which has a command behind it). `KEY = value` on its own runs: that is a README's mistake.
3. Prompt style: in `console` blocks or blocks where lines start with `$ ` or
   `% `, only prompt lines are commands; the other lines are the expected
   output shown in the README. In shell blocks, `> `, `➜ `, `❯ `, `λ ` and
   `~ $ ` count too if the first line that isn't a comment has one, and so do `>> `, `$> ` and `(venv) > `. So does
   `sub$ make` or `~/sub$ make` below `$ cd sub`. `(venv) pip install x`, always a syntax error in bash, is run
   without the `(venv)`, if what follows is a known command and it stands where one starts. In a block with `$ `
   lines it has to be the name of an environment, as `(1) pip install x` may be output; `(gpu)`, `(Windows)` and
   `(dry-run)` never are one. `[me@host ~/dir]`
   right above a `$ ` line is part of that prompt. Below a prompt of another shell (`root@host:/# make`,
   `x$ make`) nothing is compared, up to the next command.
4. Other OS: `brew`, `choco`, `winget`, `dnf`, `pacman`, PowerShell and the
   like, or a comment such as `# Windows`, drop the command. A label right
   before the block ("On macOS:", "For Python 3.13 on Windows, ..."), the `<summary>` of the `<details>` it
   is in, or the innermost heading that names an OS drops the block, but not "Apple Silicon / CPU", nor a heading
   if the block itself begins with nothing but `# macOS and Linux` or the like. The first
   command that uses
   what only a dropped one installs (`cmake ..` after `brew install cmake`)
   ends the block there, `couldn't-verify: other OS`, unless the image has it
   (`git`, `python`, `node`, ...) or a line above puts it there another way (copied or downloaded into a folder `bin`, from a `.deb`
   file, `make install` of its source, or the script of its site): what follows may need what it makes.
   Nothing left but comments and such commands -> `skip: other OS`. A program or folder by its
   Windows path is for Windows too (`.venv\Scripts\python`, `.venv/Scripts/pip`, `.\run`, `C:\x\y.exe`,
   `cd a\b`, `python a\b.py`; an unquoted backslash before a letter, which bash would drop), and so
   is `copy`. One that later steps can't do without (a venv's program other than `activate`, `cd`, `mkdir`,
   `copy`, `python` or `pip` with a path) isn't dropped: it ends the block, `couldn't-verify: other OS`, unless
   a comment says it is for Windows or the block also has the `/bin/` way. If a comment beside such a program
   gives the path of the same program in the same venv for macOS or Linux (`.venv\Scripts\python x.py  #
   macOS: .venv/bin/python`), unrot uses that, for the whole venv and README, and a note says so. These drop nothing: a comment that gives the
   other system's own command (`# On Windows: .venv\Scripts\activate`, `# Fedora: sudo dnf install x`), a
   comment after a command with text after a colon (`x  # Windows: y`), and a
   sentence about a system ("Windows is not supported.", or "Windows: download
   it from x.org", which is all there is to do there). Text that also
   names Linux doesn't count.
   A block for another shell (fish, zsh, Nushell, Elvish, Xonsh, tcsh) is
   `skip: other shell` (PowerShell counts as another OS): the line above it, the `<summary>` it is under or its heading
   names that shell, and not bash too, or the line above names its settings file. A heading
   covers the first block under it, and later ones only if they have no text of their own or
   name a shell or its completions; the README's title covers none. Of what is for zsh, only
   its own is skipped (`.zshrc`, `fpath`, completions), never an `export` or an install,
   which bash may need too.
   Whatever the text says, a block is for another shell if all its commands are ones that only zsh has
   (`bindkey`, `zstyle`, `setopt`, `autoload`, ...), or if it begins with a pipe into a bare `source`, as in fish, it or
   the text above it names fish, and it names no other shell. Without fish that is a mistake, and runs.
   A single line that loads what a program prints for another shell (`eval "$(demo completion zsh)"`, `demo
   completion fish | source`), with nothing behind it, or only sets up zsh is left out as `other shell`, whatever is
   around it.
   If the README's first sentence says the project itself is for another OS
   ("... on Apple silicon", "Arch Linux installer", "the Windows operating
   system"), every block is skipped. These don't say so: "Apple Silicon with a CPU fallback", "styled after a design
   for Windows", "Windows PCs and Raspberry Pi", "a library, and a Windows desktop app", "into macOS apps and
   Windows installers".
5. Then command by command (`rules.py`); the first one that needs something
   the machine lacks ends the block there, `couldn't-verify` with the first
   reason that fits:
   - `needs Docker`: `docker`, `docker-compose`, `podman`.
   - `secret`: a key or token set to a stand-in (`OPENAI_API_KEY=sk-...`) or
     never set (`$HF_TOKEN`), and `x login`, `aws configure`, `git push`,
     `twine upload`, `x deploy`, also behind a runner (`uvx x login`), or a
     header with a stand-in (`curl -H "Authorization: Bearer YOUR_TOKEN"`). A
     real value (`PGPASSWORD=postgres`) is fine, and so are a made-up
     `--token mysecret` (unless the line goes to another host), `x deploy --dry-run`,
     `x deploy init` and a deploy to `localhost`. So does a comment between
     two commands that tells the reader to fill in an API key; if the next
     one is `cp .env.example .env`, that and the installs after it still run.
   - `placeholder`: `<your-...>`, `YOUR_ID`, `your-project-name`,
     `path/to/x`, `vX.Y.Z`, a version as a word in an address or where a version goes (`/v[VERSION]/`,
     `x==VERSION`; not a file `VERSION`, nor below `VERSION=1.2` in the same block, where only the `$` is forgotten), `DATA_PATH`, `[options]`, `...`, or a `$VAR` the README
     never sets above. Also `--model MODEL`, `[RUN_ID]`, `BVxxxxx`,
     `https://x.dev/USERNAME/` (not any word in capitals: `NVIDIA` is an owner), and a file in a
     top folder Linux doesn't have (`/user/tf/example.tf`). `/desired/path`, `caminho/para/x`, `192.168.x.x` and
     `python3.x` are some, too. Not in echoed text, quoted
     prose, heredocs or comments, nor as the name of something being made
     (`mkdir your-app`), unless that is `/path/to/x`, which only root could
     make. `git clone https://github.com/your-username/demo` in demo's own README, other than for
     contributors, gets unrot's copy of the project (`unrot-copy/demo` in the script), so what comes after it runs. The step
     itself still ends as `placeholder`, and a note says so. Not with options after the address (`-b dev`).
     If a command ends with the error that a file of the project isn't there, that is an `unclear error`: the copy may
     have less in it than the repo that the reader is to name. `cd your-project`, `cd /path/to/project` and a `cd my-app` that nothing in the README
     makes run if the next command starts something there and needs no code: `demo init`,
     `git init`, `python -m venv`, `npm install x`. They go to a new, empty git repository,
     `~/my-project` (3.3), and a note says so. Not if the repo has that folder, or a block above names it
     (`demo new your-app`) and so may make it. If a command after it fails, that is an `unclear error`, not
     the README's mistake, unless no project could make a difference (an option in the command that
     doesn't exist, a package that isn't there, an import that fails inside the installed program), and
     what fails in later steps may depend on it. Before `demo scan`, `pip install -r requirements.txt` and the like it
     stays a placeholder: an empty folder would say nothing about them. Options in brackets (`x check [--json]`) are left out and the
     command runs, unless other usage syntax is left (`[-x [NAME]]`). An error
     that it needs an option isn't the README's: brackets only say what there is.
   - `GPU`: `nvidia-smi`, `--gpus`, `--multi_gpu`, `--gpu-ids`,
     `--device cuda`, `CUDA_VISIBLE_DEVICES=0`, a build with
     `-DGGML_CUDA=on`. Installing CUDA builds of a package works without a
     GPU, so that runs.
   - `opens an editor`: `nano .env`, `code .`, `$EDITOR x`, which wait for
     the reader.
   - `needs your file`: a script, app module or config that the repo doesn't
     have and no earlier command writes or downloads. Without the README
     saying "create `main.py`", only for a bare name: a missing
     `tools/demo.py` is more likely a file the repo moved, which is the
     README's mistake. Nor for a script after a command that set up the repo itself
     (`pip install -r requirements.txt`, `npm install`) in a repo that publishes no package, as in an app's
     README, unless this one says "your script", has the file's name in its text ("copy `bot.example.py` to
     `bot.py`"), sends the reader to some folder ("each folder is an example"), speaks of a plugin or extension
     (`python main.py` then starts the program that it is for), names a folder of the repo that has the script ("in the `backend`
     folder"), or shows code above that imports the project's package, or code for such a script in the same
     section. After a clone, `init` or `cd` to a folder unrot can't
     look into, only for names like `my_script.py` or `input.mp4`. The same
     goes for `input.x`, whatever `x` is, and for a bare file name given to an installed tool (`ludwig train
     --dataset reviews.csv`, `x < notes.txt`), but not to `cat` alone, `cp`, `pip`
     and the like, not after a flag like `-o`, and only the first of several
     plain arguments, as the next may be what the tool writes (as any may
     after `export`, `dump`, `backup` or `screenshot`). Also to `cat notes.txt | x`, if `x` is the project's
     own tool and no command before it could have made the file. A file that
     only a command that didn't run would have written is missing too.
     If the README shows the whole file, unrot makes it, as the reader would, and
     runs the command (`shown.py`): "create `main.py` with:", a fence titled
     `main.py` or beginning with `# main.py`, "save the code as `main.py`". The
     newest version counts, and the README's other files are written with it, over
     one that a command made, but never over the repo's. `go run .` gets the
     `package main` that the README shows right above it as `main.go`, unless the
     README has its reader work in the repo, or that has a Go program in that folder; in the reader's own folder unrot adds
     the `go.mod`. After `cargo add x`, `go get x` or `npm install x` of the repo's own package (3.3), a bare `cargo
     run`, `go run .` or `node .` gets the `src/main.rs`, `main.go` or `index.js` that the README shows, up to the first
     step that works on the repo. "Create a `.env` file:", or a block right below `cp .env.example
     .env`, adds its `NAME=value` lines to the `.env` where the next program runs,
     unless one is for the reader to fill in, not every reader needs them ("if",
     "optionally", "can", "override", "for production", "for example"), or another such block
     sets the same name to something else. What fails from then on couldn't be verified. In a
     README that only installs the package they go to a new folder, not into the
     repo, unless the command needs something else from the repo. Not if the code
     has something to fill in, or can't be all of the file (`# ...`, a syntax error,
     a name that it never sets, an import of the reader's own `my_app`, or nothing but
     `NAME = value` that isn't said to be the program, unless that is a `config.py`, say), if it would be
     Django's `manage.py` and doesn't look like one, or if a
     command makes it ("This creates a `config.yaml`:"). Code that isn't said to be
     that file, but comes right before the command, is tried too; what fails with
     it, or with a config file, which may need more than the README shows, couldn't
     be verified ("may come from what unrot wrote: main.py from line 9"). Unless the
     error is one that no such file can cause: a package or address in the command
     that isn't there, a program that isn't installed (but one may be missing in a `requirements.txt` that the
     README shows), an option it doesn't know.

   The commands of one line are checked in order, so `cd x && python y.py`
   looks for `y.py` in `x`; if one of them can't run, none of the line does.
   `cd` and `source` in a subshell or `$(...)` end there. Known gaps,
   left since READMEs hardly ever have them: the words of an extglob pattern
   (`rm !(docker|a)`) are read as commands; `<<E"O"F`, a `[[ ]]` over
   several lines and an unquoted `(` in `${x//(/a}` aren't understood.
6. Server patterns: `uvicorn`, `flask run`, `python -m http.server`, `npm run
   dev`, `docker compose up` (no `-d`); any `x serve`, `x server` or
   `x-server` with a `--port`; or a command whose own comment ends in a
   `http://localhost:5000` address -> `background`. So is any other last
   command that has a `--port 8000`, that is called a server or an app
   (`fcc-server`, `python webui.py`, `./start.sh`, `nanobot gateway`, `npm run preview`; the
   names come from the study's READMEs), or that is followed by a paragraph with a `localhost:8000` address, unless it is a client (`curl`, `psql`,
   `x-client`) or only prepares something (`install`, `init`, `build`). A
   server known only from a `--port`, its name, its comment's address or the
   text below is a guess (3.3): many a bare `x serve` talks over stdin and
   never listens.
7. Otherwise -> `run`.

Decided (Dec 21): **install commands written in prose are run too.** Black's
README says "can be installed by running `pip install black`" in a sentence,
and its first code block assumes that already happened. A human would run
it, so the planner adds inline code that looks like an install command
(`pip install x`, `npm install x`, ...) as a step before the next block.
A block that only uninstalls what a later block runs is skipped: nobody follows a README in
that order. If other commands come first in it (`pip install -U demo`, then `pip uninstall demo`), those run, and the
uninstalls at its end are left out. Skipped is also a block that only uninstalls the project, if nothing runs after it: unrot still checks
the Python examples and the programs that the README names (section 4), which needs the project. This counts for pip, pipx,
uv, npm, pnpm, yarn, bun and cargo. If one of the last five installs anything in between, the uninstall runs, as they
don't put a program where another package has one.
Such a README also gets a **"not copy-pasteable"** note in the report, and a
mark in the study's score, because the install step isn't in a code block.

Decided Dec 21 for week 3, after running the week-2 selection over 156 real
READMEs:

- **Alternatives:** when a README offers the same package through several
  installers (`pip install x`, then `conda install x`), the first one the
  image can run is run and the others are skipped as `alternative to line N`.
  "Can run" means the tool is in the image or an earlier block installs it.
  It must be the same package (extras included: `x[dev]` is another one, except to conda, which has none; a
  system package from `apt` or an install script and a Python library
  of the same name are two things, and both run, unless it is the README's
  own package and no later step imports it or runs `python -m x`; what `pipx` or `uv tool install` brings isn't a
  module either) in
  the same part of the README, where all sections about installing are one
  part ("Usage / Installation" too, "Contributing / Installation" not). The
  same package from a git URL or from source (`git clone`, `cd`, `pip install
  [-e] .` or `python setup.py install`; also without the clone, for the
  package the README is about) is another way too, even with the same tool
  (and `pip install -e .` and `uv pip install -e .` are two ways),
  but not in a contributor section, and not if a later block goes into the
  clone. `curl .../x/install.sh | sh` and `npx @smithery/cli install x` count as ways to install `x`, and so
  do `uvx x` and `docker run x`, but only in a section about installing (not `uvx --from x y`, which may be a step of
  its own: `uvx --from sphinx sphinx-quickstart docs`);
  `docker run -d redis`, or with `-p` (and a `docker pull redis` for that or for
  `docker compose up`), is
  a service, not a way to install pip's `redis`. From
  source may be spread over consecutive blocks of one section (the clone,
  then the install). In the sections about installing, and only once an
  earlier block has installed the project, five more kinds of block are
  alternatives as a whole:
  - **Docker as another way to run the project:** all its commands are
    Docker's (or a clone, `cd`, an alias), and it builds the repo's own image
    (`docker build .`) or uses one with the name of an installed package.
    `docker run postgres` and `docker compose up` still need Docker.
  - **Another way to make a virtual environment:** blocks one after the
    other in a section, here also before any install, that each only make and
    activate one, with different tools (`python -m venv`, `uv venv`, `conda
    create`). Also under headings side by side that name the tool or say
    "Option 1", there with the same install in each. A later block that starts
    with `conda activate` goes too if the other section runs the same; if that
    section came first, only its `conda activate` lines go.
  - **The same install again, in a place of its own:** a virtualenv or
    `apt-get install python3-pip`, then the `pip install x` that already ran.
  - **Another version of what is installed:** only installs with a blank for the version (`x==VERSION`), below "To
    install a specific version:", "If you need an older version" or the like. One with a real version (`x==1.2`)
    runs: it may not exist, or a later step may need it. If it took away the version that an earlier `pip install x`
    brought, an error of that package's program or module in a later step is `couldn't-verify: may depend on line N`,
    and a `fail` only with `--strict`: a reader takes one of the two.
  - **Changing an install that was left out**, with the same tool: after
    `pipx install x` was, so are `pipx inject x y` and `pipx upgrade x`.

  Inside a block only the lines of the other option are left out; if the rest
  of the block, or a block in between, needs installs that come later in the
  README, those run in its place. Not an `apt install`, if the README adds an apt repository (other than `universe` and the like) between the two, or
  runs a downloaded script or gets a `.deb` file in the block of the install, above it. If a step then lacks the program that
  its own, left-out line would have installed, it runs again as soon as the other option has brought it. An option under a label for another OS is
  never the one kept, and a block that makes a virtualenv or folder that a
  later block uses isn't left out. `npm install`, "or", `yarn install` and
  `npm run dev`, "or", `yarn dev` are the same script with another tool: in
  one section (or the sections about installing), with no `cd` between them
  or after the same `cd` in blocks of their own, npm's runs if the README
  doesn't install the other tool. So are `npx x`, `pnpm dlx x`, `yarn dlx x` and `bunx x`, and
  `npm create x` and the like (`deno init --npm x`, `deno create npm:x`). deno and mise give way to another tool: what they install isn't on the `PATH` yet. An SSH clone, or `gh repo clone x/y`, gives way to the same one over HTTPS
  in its section. `uv run x`, "# Or", `x` are one command: the second is left out. So is a block that starts
  with "Or" and the same `git clone` and `cd` as the one before it, and only installs, unless later steps may
  need it. "With pip:" `pip install x[y]` and "With conda:" `conda install x-y` are two ways as well (`y` is one of the
  extras, `all`, `py` or `python`). If no
  `conda install` is left, blocks that only set conda up for it (`conda config`, `conda search`) go too.
  **Installing the project with its own tool** (`uv sync`, `poetry install`,
  `pdm install`, `pipenv install`, `pixi install`, `rye sync`) is one more way
  to do the `pip install -e .` or `pip install -r requirements.txt` next to it, but only
  if the README says so (the later one starts with "Or" or is under a heading
  like "uv", or each has a heading or label for its tool) and hasn't installed the tool: unrot looks for the installs it
  knows, and for the tool's name in the commands before. Without such words it may be a step of
  its own (`conda env create`, then `pip install -e .`), and with the tool, later
  commands need it (`poetry run`): then it runs. The same goes for one after a clone of
  the package that the README also installs by name. "Or", "with" and the headings about installing count in ten
  other languages, too ("O con uv:").
  `pip install -e .` in two folders is two installs, unless the second
  needs a tool that isn't there and has no `cd` to a folder of the repo. `plan` shows each line left out (`left_out`
  in the JSON).
  A new user picks one. The cost: a broken second option goes unnoticed, so
  the report lists what was skipped. If the only way offered needs a tool the
  image lacks, it still runs and fails with "assumes a tool". Known gaps, left
  since each extra rule here has broken more common READMEs: if
  the option kept comes after a line that can't run here, the package isn't
  installed at all (later failures "may depend on" that line); an `npm install -g x`
  and a pip package of the same name count as one (without `-g` they are two
  libraries, and one way for each language runs); clones of one repo under two
  names count as two projects, and a folder with the title's first word as
  the repo; with uv installed, a block between `cd ../b` and its `pip install` can
  hide that install from the one in `a`; a whole block left out takes its `cd` with it,
  unless the install that runs instead comes later, for that same folder
  (still lost: `cd backend && uv sync` when the package itself is installed by name earlier);
  yarn installed by a tool unrot doesn't know (`volta`) counts as
  missing; blocks for "a second terminal"
  run in the same shell.
- **After a `couldn't-verify` block the run goes on** (section 4). A later
  block that passes counts. One that fails becomes `couldn't-verify: may depend on line
  N` if the step that wasn't run could be the cause, and stays a `fail` if
  its error shows that it isn't (section 4).
- **The good lines before a placeholder run.** In `pip install x` followed by
  `export KEY="your-api-key"`, the install runs and can fail for real; then
  the block stops, `couldn't-verify` at the placeholder's line.
  One mistake is a `fail` whatever the reader fills in: a `\` that isn't the last
  character of its line (`--config "<file>" \  # yours`), before a line that starts
  with an option. The shell runs that next line as a command of its own.
- **Docker** commands are `couldn't-verify: needs Docker`: there is none in
  the container, and handing over the host's would break the sandbox.
- **Files the reader is meant to write** (`python optimize_toy.py`, not in the
  repo and not created by an earlier block) are `couldn't-verify: needs your
  file`.
- **Other-OS lines are dropped one at a time:** a block with `brew install x`
  and `sudo apt-get install x` runs the apt line. With nothing left, the
  block is skipped as `other OS`; if a later line needs what a dropped one
  installs, the block stops there (3.2, rule 4).
- **Untagged and indented blocks**, and console blocks without prompts, run
  only if every line looks like a command. Not if the last one is `[ -f x ] && . x`, for a `~/.bashrc`: it returns 1
  where there is no x. Nor if it has a `dpkg -i x.deb`, unless a line above gets that file.
- **An install command in prose** (in backticks, or the README's only one, in a quote that is all there is under "Installation": `> pip install demo`) runs only if no code block installs
  anything (a file tree, a config file or a block for another OS doesn't count), and only a plain install, not an optional extra. Nor does it run if its own sentence says that nobody is to run it, or not yet
  ("isn't on PyPI yet, so `pip install x` won't work", "Coming soon: `pip install x`", "don't `pip install x`"). That has to be
  said right beside the command, or by all that leads up to it, and of nothing else: after "Homebrew is planned;" or "It isn't on
  PyPI, so" the command may well work. "If you don't have it" and "doesn't work on ARM" are for some readers, and "we don't recommend"
  only means that there is a better way. If it turns out that the package isn't there, "isn't on PyPI yet" counts (section 4). Of several, the
  project's own package is preferred (named in the title, else the one the
  README mentions most). One for the project itself also runs from a table's
  cell, or if the only "install" in a block is its own command's (`demo install x`)
  or a `docker run`, or an editable one for tests (`pip install -e '.[test]'`, unless under "Installation").
  Neither does `uvx demo init` count as one if a later command is a plain `demo`. Beside installs of only other
  things (`apt install ffmpeg`, `pip install pytest`, `pre-commit install`, `poetry install --with tests`), it runs if it is a
  plain install of exactly the project's name, also as a bare line that is all there is under "Installation", or with
  an extra in "Install with `pip install demo[x]`". Then nothing but "Install it with", "PyPI:" or the like may stand before
  it, the sentence has to end there, the section has to be one on installing (not a changelog, a roadmap, an FAQ or one on
  developing), and nothing next to it may say "not", "until", "deprecated" and so on. The
  project's own names are the title, the repo's name and the one in its `pyproject.toml`. None is run if the project itself is for another OS. It is a step of its own, `install command in prose`
  (`in_prose` in the JSON, with the first free `index`). The README gets
  the "not copy-pasteable" note even if it has no code blocks.
- **A clone that nobody enters.** `git clone x` and `pip install .` without a `cd` fails where it runs.
  In a block that is left out as another way to install, a note says so, and the README doesn't pass (section 4).
- **Contributor sections still run.** The JSON has each block's headings, so
  the study's review can tell a contributor step from a user's (section 7).
- **`.unrot.toml` waits until after the study** (section 6 has its design). HTML comments gain `run` and
  `background` next to `skip`.

**How good the rules are.** `study/labels` has labels for 470 blocks from 75
READMEs outside the top 500 (the first 15 blocks of each that are shell,
untagged or indented; the text is the PyPI copy), written by Claude sessions
that hadn't seen the rules, following `study/labels/GUIDE.md` (its last three
rules on installs, syntax and the reader's own files were added for the last
25 READMEs). **No person checked them**, and any number quoted from here must
say so. `study/score.py` compares them with the planner. Each round was
scored once on READMEs the rules had never seen:

| On unseen READMEs | Round 1 (25 READMEs, 180 blocks) | Round 2 (25 others, 140 blocks) |
|---|---|---|
| Same action as the label | 63% (95% interval 50% to 75%) | **60%** (49% to 72%) |
| Week-2 selection, for comparison | 48% | 43% |
| Of the blocks executed, the label says not to | 50 of 114 | 35 of 91 (38%) |
| Of the blocks the label says not to execute, executed | 50 of 114 | 35 of 80 (44%) |
| Of the blocks the label says to execute, not executed | 2 of 66 | 4 of 60 |

(In round 1 both of the first two happen to be out of 114.) `score.py` prints
the first two for the planner as it is now. It has only the READMEs, not the
repos, so the rules can't look up which files exist: some "needs your file" and
folder decisions differ from a real run.

On the 50 READMEs they were improved on, the round-2 rules agree with 86% and
82%. On the same 140 unseen blocks the round-1 rules agree with 55%, so
round 2 gained 5 points there, which may be chance (95% interval -4 to +13).
**More rules mostly raise the score on READMEs already seen**: what is left is a
long tail that needs an understanding of the project (every `pqa
ask` needs an LLM key, said once in prose; `nb run` never stops). Two labeling
passes agree on 93% and 99% of the unseen blocks, but both are by the same
model, so that shows the labels are consistent, not that they are right.

What follows for the study: a block that runs though it shouldn't have only
hurts if it then fails and is counted as the README's mistake. That has to be
caught after the run, not only by the planner. The number of blocks the rules
get right is not a number for the launch post.

### 3.3 Runner

One Docker container per README, one `bash` process inside it that lives for
the whole run, so `cd`, `export`, `source .venv/bin/activate` and `alias`
carry over between blocks, as they do for a human in one terminal. One thing doesn't: where
bash found each program. It looks again in every block, as in a new terminal, so that a program that the README
builds is used from then on, also if an earlier download of the same name, further down the PATH, couldn't start here. `pipenv shell` would open a second
shell, so this one takes over its environment and the settings of its `.env` instead.

**uv's virtual environments** (`retry._enters_venv`; decided Dec 29). uv puts what it installs into the project's `.venv`,
and whoever uses uv often has one active, so a README easily leaves out the activation or `uv run`. If a step lacks a
program, or its `python` a module, that is in the `.venv` that uv made (its `pyvenv.cfg` says so) in the shell's folder, in one above it or in
the reader's project, the rest of the step runs again as if that were active, and only that step. If `uv pip install` finds no
environment, unrot makes one with uv in a folder of its own, outside of the project: it has pip, and finds what pip installed before.
Its programs and its Python stay on the PATH, but it is active only for that step, or a later `uv venv` and `uv pip install` would
install past the project's `.venv`. A note says so, unless the README speaks of a virtual environment (for a program that is in the `.venv`: has
its reader activate it) above the step or right below it. With `--strict` it is a failure then, "needs an active virtual environment, which the
README doesn't mention". If an earlier step made the environment that `uv venv` is to make, uv asks whether to replace it,
and fails without a terminal. Most such READMEs show two ways to make it, and a reader takes one. unrot goes on with the one that is there, as
later steps may need what the first way put into it. If `uv venv` names a Python, it gets `--allow-existing`: that keeps all if the Python
is the same, and else changes to the one that the README asks for.

How a block runs (accepted Dec 21, revised after the second audit):

1. The container's first process is a small shell loop that sleeps until the container's time is up
   and collects the processes whose parent has gone, as on any machine: a stop script that waits for its
   server would never end if they stayed as zombies. Not `docker run --init`, which podman can only do with one more
   program, and where a README's `killall sleep` would end the container. Its entrypoint is cleared and its
   log driver off; one `bash --noprofile --norc` is attached with
   `docker exec -i` and lives for the whole run. Decided (Dec 22): it has
   limits, so a runaway README can't take the machine down: 8 GB of memory
   with no swap on top (`--memory`), 4096 processes and threads
   (`--pids-limit`), both far above what installing and trying a package
   takes. `--cpus` has no default: a busy loop only slows the machine down until
   its timeout, and Docker refuses more CPUs than there are. `--runtime runsc` runs it
   on gVisor, where that is installed; its runtime needs `--allow-suid`, or
   `sudo` fails. unrot sets no disk limit itself: gVisor has one,
   `--overlay2=root:self,size=35g` in the runtime's arguments. `/dev/shm` may take as much as the memory, and
   counts as such: with Docker's own 64 MB, a program that shares memory dies of a "Bus error".
   On gVisor, running out of memory ends the whole container and not only one
   process. unrot learns the cause from Docker's events, and the later blocks
   are `not reached`.
   The shell stands for a reader's terminal, so it has a `TERM` and a `SHELL`, and it alone gets past the lines
   with which Debian's and Ubuntu's `~/.bashrc` sends other shells away (only if they are exactly the usual ones): `source
   ~/.bashrc` and `~/.profile` then set what an installer has put there, and whatever their last line returns,
   the step doesn't fail for it. Of Ubuntu's own file it has `ll`, `la` and `l` from the start, as functions: the README's own
   `ll() {` replaces them, and a program of that name goes first. `stty -ixon` gets a terminal of its own to set, and
   the warning of `bind` that there is none doesn't count. `exec $SHELL` and `exec bash`, which would end the shell, read these files again
   instead (`_as_in_a_terminal`). Known gap: variables that aren't exported, functions and aliases survive that.
   An installer often changes `~/.bashrc` and says that a new terminal is needed; the README may not. So if a step
   fails for want of a tool, an earlier step has changed `~/.bashrc` or what bash reads after a login, and a new shell has
   the tool once it has read these files, and only then, unrot reads them in the README's shell and runs the step again from there
   (`open_terminal_for`). The folder, the variables and an active environment stay. A note says that the README should
   mention it, unless it does, above the end of the step or in the text right below it. With `--strict` it is a failure
   then, like a tool that the README never installs: "needs a new terminal, which the README doesn't mention". The run goes on
   with the tool. If the text between two steps says to open a new terminal, unrot reads the files before the second
   one runs (`open_terminal`), so that nothing in it runs twice. Not within one block: whoever pastes that gets the error. Changes to zsh's or fish's files do nothing.
   The shell has no history, though a reader's has: at a terminal, `echo "#!/bin/bash" > run.sh` says `!/bin/bash: event not found`
   and doesn't run (`script.history_expansion`). unrot looks for such a `!` in double quotes in the blocks that worked, and leaves a note;
   with `--strict` the step fails, and the run goes on. Not in a here-document, a script's text (`#!` at the top) or a block marked `sh`, nor
   after `set +H`. Known gaps: a `!` without quotes (`Hello!;`), `!(`, and `!!`, which prints an earlier command and goes on.
   `!$`, `!*`, `!^` and `!1` put in words of one: for these the note says so, not "event not found".
2. Each block is written as root to `/tmp/unrot/block_<n>_<random>.sh`,
   mode 0444, in a root-owned directory, so a block can't replace a later
   block's file (a FIFO or a link to `/dev/null` would hang it or fake a
   pass). The directory is a small tmpfs, so unrot can still write there
   when a README has filled the disk. It also keeps the rest of `/tmp` on the
   container's disk on gVisor, which otherwise puts an empty `/tmp` in memory.
3. The shell checks it with `"$BASH" -O extglob -n`, then runs
   `\builtin source FILE </dev/null`. `source`, not `bash FILE`, is what
   keeps state. Job control is on while a block runs (`set -m`), as in a terminal: each command has a process group of its
   own, so a script with `trap "kill 0" EXIT` ends its own jobs and not this shell, and `fg` and `kill -INT $!` work. If a
   command ends by SIGINT (a Python program that sends it to itself), bash drops the rest of the block: the step fails at that
   line with 130, and the shell goes on for the next one. It is no failure on the last line if that has `|| true` or a pipe. Known gap: a reader who types the
   lines one by one goes on with the next line. What bash
   then says of a stopped job (`[1]+  Terminated  ./server`) is taken out of the output. What the README puts in `PROMPT_COMMAND`
   runs before each block, without its output, as direnv's hook sets there what a folder's `.envrc` says. Within a block it doesn't run
   between the lines, as it would for whoever types them. stdin from `/dev/null` stops `pip` or `apt` from reading
   our control channel and makes prompts get EOF instead of hanging. Our
   plumbing calls builtins as `\builtin x` (aliases can't replace it), the
   saved options are restored the same way, a README function named
   `builtin` is removed before plumbing runs, and the ERR trap's logic is a
   read-only function. This stops accidents, not a README that sets out to
   fool unrot; the study's sandbox is the defense against that.
4. After the block, the shell prints a sentinel line with a random nonce,
   the exit status and the failing line on a file descriptor of its own
   (87), so a block's `exec >/dev/null` can't hide it. `set` options,
   `extdebug`, `BASH_XTRACEFD` and DEBUG/RETURN traps are restored, so
   `set -e`, `set -x` and friends stay inside the block that set them.
   Other `shopt` options (`extglob`, `nullglob`, ...) carry over, as they
   would in one terminal.
5. A block **fails** if it ends with a non-zero status, if an `ERR` trap
   (top-level commands only, the same rules as `set -e`, so `cmd || true`
   and `if cmd` don't count) recorded a failing line, or if bash printed an
   error for one of its lines (`FILE: line N: ...`, warnings and the notice
   about a job that the block's own `kill` ended aside; but the warning about a here-document that never
   ends, as its `EOF` is indented or has a space behind it, is an error at the line where it begins: it has taken in
   all that is below),
   unless that line handles failure itself (it has `||`, or starts with
   `if`, `while`, `until` or `!`; decided Dec 21 after the third audit), as
   in `cd build || mkdir build`. A block's `set -e` makes the block stop,
   never the shell; in a script the block sources, `set -e` keeps working
   after a function returns on a failure. pipefail is not forced:
   `curl ... | head` is fine, as in a real terminal.
   (This reverses two week-1 choices, a pass for a block that ends on a
   failed `a && b` and forced pipefail, after the second audit showed
   `git clone ... && cd ... && pip install -e .` passing when the clone
   failed. Known gaps: a failure in the middle of `a && b` that prints
   nothing, followed by more lines that succeed, is not caught, as bash
   doesn't tell; bash's error inside a function
   fails the block even if the function's caller handles it.)
   One exception: a block that does nothing but pipe one download into a
   shell (`curl -fsSL .../install.sh | sh`) runs with pipefail. With a dead
   link the shell reads nothing and exits 0, and the block would pass. A
   script that ends before its last byte is read is still fine. In a block
   with other commands, whose own functions may count on pipefail being
   off, curl's or wget's own error is what shows it, if it names the README's own address
   (section 4, `printed an error`). If it is the block's
   last command, or one like `bash -c "$(curl ...)"`, it fails when the
   last line of output is curl's or wget's error.
   Also known and accepted: a block that removes or replaces unrot's ERR
   trap (`trap - ERR`) is judged on its exit status and bash's messages
   only; `set +E` plus a failing function under `set -e`, or a sourced
   script with a syntax error under `set -e`, ends the shell, which is
   reported as a failure with `shell exited` (a user's terminal would close
   too); `extdebug` with a DEBUG trap that returns non-zero hangs the
   shell until the block timeout.
   `wait $PID` that says how a job ended by a signal that someone sent it (129, 130 or 143, as after `kill $PID`) is no
   failure, but a crash or a `kill -9`, which the kernel also sends when memory runs out, is, and so is any with `set -e`.
6. Output is stdout and stderr merged; the last 64 KB of each block is
   kept, and a background process can't fill the host's memory.
7. Timeout per block (default 10 min) and per README (default 30 min),
   counted from when the container is up. Since Dec 25, a block that is still
   installing something at its limit goes on, within the README's: many big
   packages take longer than 10 min, and that isn't the README's mistake. unrot
   looks at the processes in the container (`pip install`, `conda create`,
   `npm ci`, `uv run` before it starts the program, ...; also a compiler of Rust, Go or C, as `cargo build`
   in a new clone compiles as much as `cargo install`), at the limit and then
   every 30 s. Once none of them runs, what is left of the block has 10 min.
   The wait for a server (3.3) is prolonged in the same way. With
   `--block-timeout`, the limit is exactly what the user set. On timeout the block is
   stopped, and the run goes on in a new shell (3.3), or stops with `--strict`. If it was the README's
   time that ran out, the run ends there, and the block is `couldn't-verify: README timeout` (a failure with `--strict`): it
   may have needed a second more or an hour. If a block runs `exit`, the shell dies;
   that block fails with `shell exited` and the run stops.
8. Planning has a limit of its own, 60 s (a real README takes well under
   one), so that a README built to be slow can't hang the study: unrot
   exits 2. So does putting the report together from the results.

**The repo in the container.** The host's checkout (a local folder as it
is, or unrot's own blobless clone at a pinned commit) is copied to
`/opt/unrot/repo`, as a tar stream into `docker exec`: `docker cp` can't
see the files of a container on gVisor. Before any block runs, every git config in it (the
repo's, `config.worktree`, each submodule's under `.git/modules`, and those
of other clones inside the folder, bare ones too) is scrubbed of credentials:
`http.*.extraheader` (where `actions/checkout` keeps its token), cookie
files and proxies, `credential.*`, `include*`, `url.*` rules
(`insteadOf`) and `[http "<url>"]` sections whose URL has a user in it, keys named like a password, token or
secret, and `user:token@` and `?private_token=...` in any URL. The reflog's
URLs get the same, and `FETCH_HEAD` and `.git/credentials` files are deleted.
Not touched: the hooks of repos inside the folder and commit messages, which are the repo's own text, and a
`.git/config` that is a symlink. Files that git ignores aren't copied (since Dec 27): a new user doesn't have
them, a forgotten `npm install` or `.env` step passed because of them, and they may hold secrets. The user's own
ignore file counts as well (their config names it, never the repo's), and so do those of the submodules, clones and
worktrees inside the folder. If git can't read the repo, unrot stops with exit 2; an empty `.git` is no repo.


For a folder that git tracks in a bigger repo (`packages/app`) that repo is copied, as a step may need `../core` or the workspace further up.
Outside the folder only `.git` and what git tracks go along, in submodules too, but not a file whose changes git is told to ignore
(`skip-worktree`, `assume-unchanged`), or that git-crypt or transcrypt encrypts, nor git-crypt's key (a submodule's or a worktree's neither): people keep secrets in those. Notes name what is new or hidden there. A line before the copy always
says which repo goes along, and how much that is from 200 MB or 20,000 files on.
The folder is copied alone if git at the top tracks nothing in it; if the top is a home folder (of any account, or with a
`.ssh` in it) or above one, as some keep their settings in git; or if git in the folder doesn't use the same `.git` as at the top. A stranger's zip,
unpacked in a private repo, can hold a `.git`, or be laid out as a bare repo without one, whose `core.worktree` names the folder above.
With a file as the target (`unrot run docs/setup.md`) the reader starts at the top of the repo, but a folder in it that has a README and nothing
that git tracks is a project of its own.

A worktree's or submodule's `.git` is a file that names a folder elsewhere. The container gets a real one, put together from the files there: what
all worktrees share, this one's own (`HEAD`, the index), and the config without `core.worktree` and `core.bare`.
`extensions.relativeWorktrees` goes from every config, as the image's git refuses a repo with it. `git clone` would lose what is staged and the real `origin`, breaks a partial clone, and
has had holes that let a crafted repo on the disk run a program. The folder there must name this one in turn, or `run` stops with
exit 2: a stranger's `.git` file may name any repo of the user's. In a worktree, submodules have no `.git` until `git submodule update --init`.

unrot's own clone on the host ignores the
user's git config, credential helpers, hooks and SSH agent.

**The git wrapper.** `/opt/unrot/bin/git`, first on `PATH`, turns a
`git clone` of this same repo over https (or http) into a copy of `/opt/unrot/repo`,
so the README is tested at the pinned commit without cloning it again. It
accepts git's `-C dir` and `-c k=v` options (as separate words, like git)
and the clone options that don't change what lands on disk (`--depth`,
`-q`, `--single-branch`, `--filter blob:none`, `-j N`, ...), and names the
folder the way git does (`Demo.GIT` stays `Demo.GIT`). `-b main` gets the copy too, if that is the branch
that the copy is on and GitHub doesn't say that it has none of that name. Anything else
(other repos or branches, SSH or `git://` URLs, unknown or malformed options)
runs the real git. With `--recursive`, the submodules are then fetched by
the real git, over the network, at the commits the pinned repo records,
as they would be for a new user. `sudo git clone` also gets the real git,
because sudo's `PATH` leaves the wrapper out. For a local folder, a note names the steps that got the project from GitHub itself:
such a clone, one of another branch, and `git+https://...` with uv or cargo, which don't use `git clone`.
`pip install git+https://.../demo` does, so it installs the copy. For `...@v1.0` pip goes to that tag in its own
temporary folder; there, and only there, the wrapper first drops the user's changes, which would stop git, and fetches
the tags and branches if the copy lacks that one, as after `actions/checkout`.

What `origin` is, the user's own git and ssh say, if it isn't a GitHub address as it is: `gh:me/demo` (`insteadOf`),
`git@github.com-work:me/demo.git` (a host in `~/.ssh/config`; if that file doesn't
name it, `github.com-` is enough). If the user's folder has another name than the repo, the copy gets
the repo's if a block begins with `cd` to that, and none goes to the folder's own name.

**Your copy is not a new clone.** It has changes that aren't committed, a branch of its own, and may be
behind GitHub. Git then refuses what works for a reader who has just cloned, and the README isn't to blame:

- `git pull` in the copy says "Already up to date." and does nothing, as in a new clone. The real one stops at
  the changes, or replaces what is under test with what GitHub has. That goes for `origin` and the branch that the copy is
  on, also after commits of the README's own. Another remote, branch or repo is the real git's, and so is
  `git pull --rebase` after a step of the README's changed a file.
- A new clone is on the default branch, so in the container the copy's commit gets that branch's name, whatever branch the user
  is on: `git switch main` stays where it is. No file changes. The name comes from `origin/HEAD`, or else
  from `origin/main` or `origin/master` if there is only one. After `actions/checkout` git has neither, and the copy stays on its own.
- The container's copy has none of the user's hooks (`.git/hooks`, `core.hooksPath`), no remote but
  `origin`, if there is one, no other worktrees, no stashes, and no rebase or merge that isn't done.
- Of the settings in `.git/config` only those stay that git writes into a new clone itself, and those for line ends. A filter
  (nbstripout) or a key to sign with isn't there in the container, and git would stop.
- An `origin` over SSH becomes the https address of the same GitHub repo if that can be read without a login, for `git fetch`
  and submodules with a relative address. A private one stays, and such a step `needs an SSH key`. If it is an https address, and GitHub asks for a login when a step
  gets that repo itself, the step couldn't be verified, with `--strict` too: the project isn't on GitHub yet, or isn't public.
- A sparse checkout, or a clone that borrows another one's history (`--shared`), is copied as it is, and a note says what is
  missing.
- What is left is `your copy`, and couldn't be verified, with `--strict` too: git stops at a file that has
  changes in the user's folder (not if only the README's steps changed it), at a branch that the user has already, or at a
  conflict with commits that the copy may lack, but not of branches that the README's own steps make. Never in a clone of the default branch that unrot made itself, nor if the
  README clones another repo or makes one.
- Known gap: a branch that is on GitHub, but that the user never fetched, still counts as missing.

A fork's README clones the original, and the README of a project that isn't on GitHub yet clones what
will be there. Then the wrapper takes the copy, too, or the author's own changes would go untested. The name
alone doesn't say so: a project that wraps a C library is often called the same. So a commit that a branch or a tag of the
named repo is at (`git ls-remote`, from the host, as a stranger) must be in the copy's history, too. If nobody can read
that repo, it depends on the copy: with any remote (GitLab's, say) a dead URL is the README's mistake, and without one
the project isn't published yet. Never if the package in `pyproject.toml`, `package.json` or `Cargo.toml` has
another name, or in a folder that isn't a Git repo: a package's unpacked source has less in it than its repo.
In all other cases the clone is the real git's. A note says what was taken, and if the copy wasn't tested. A fork
that is behind has no such commit, so where the two share none, the note says how to update it.

**Where the shell starts.** Inside the repo, unless the README clones the
repo in the same top-level section as its first runnable block (then in
`~`, so the clone has somewhere to go). A clone from another owner counts too
(`old-owner/x` in new-owner/x's README): the repo has moved since. The top-level section is a block's
first heading below the title; the title is a `#` heading over every block.
A later block that clones the repo with no folder of its own, from a root that
has a file or folder of that name, starts in an empty folder, as git would
refuse to clone there. The blocks after it go on from there.
A block that clones the repo and leaves it at that is often followed by one,
sections later, that expects to be inside. So a later block starts in the
clone if it names a file or folder, or uses a project file, that is in the
clone and not where the shell stands. Within one block, unrot runs what is
written: a missing `cd` there is the README's mistake.
A second section often begins where the first one did, not where it ended: `cd web` in both, or `cd api` after `cd web`.
So if a block begins with `cd x` and there is no `x` where the shell stands, it goes back to the nearest folder around it
in which an earlier block began and that has an `x`. The same goes for `mkdir build`, `cd build` and then `cmake ..` or
`../configure`, if only the folder further back has the `CMakeLists.txt` or the `configure`; the `mkdir` is a `mkdir -p`
then, as a reader goes on when the folder is there. Without such a file it stays: `mkdir demo`, `cd demo` twice may mean
a folder in a folder. If there is an `x` in `x`, as Django's `mysite` has, what the block needs after its `cd` tells which one is meant.
Each time a note says so, as in one terminal a `cd` back is missing, and maybe a `mkdir -p`. With `--strict`, unrot goes back
only if a heading stands between the block and the one that left the shell there: a new section starts afresh, but within one the
block fails as it would for whoever types it in the same terminal. Text such as "In another terminal:" between them counts like a heading. What a later block needs
in any other way is no reason to go back (`cd web`, then `python app.py` in the next block, with an `app.py` only at the top):
the README forgot something. But a block that failed may not have come to its end. If it has a `cd ..` further down, the shell goes there,
and if not, back to where the block began once a later one needs what only that folder has, with the same note.
Known gaps: a clone and a `cd` to a folder in it in one block, where no block began in between, and after a block that
failed, a file that both folders have (`Makefile`).
A block that begins with `cd <repo>` and has no clone before it starts in
the folder above, if the repo has nothing of that name, or only a folder (its package, often) without
any of the files that the block needs, while the repo itself has one: `cd demo`, then `pip install -e .`. What the block writes there isn't needed, and
with a folder of that name it stays where it is if the block uses `../`, or an earlier one used what is in the repo's
top folder: then the README does mean that folder.
For the README of `packages/app` the shell starts in that folder. A block that begins with `cd packages/app`, `cd app` or `cd <repo>/packages/app` starts
where that path begins, by the same rule, so a `packages/app` inside the folder wins. Only a folder on the way counts: `cd docs` with a `docs` only at the top
fails, as the package may have lost its own. If the README clones the repo itself, it gets the copy, and a later block that needs a file goes to
`packages/app` in the clone first. With `--file packages/app/README.md .` the reader starts at the top.
A block that adds the repo's own package to a project (`uv add x`, `poetry
add x`, `pdm add x`) is about the reader's project: it runs in a new one,
`~/my-project` with a minimal `pyproject.toml`, and so do the blocks after it, up
to a section for contributors. In x's own repo uv refuses it. A README that
makes a project itself (`uv init`) stays in it.
`cd your-project` before `demo init` (3.2, rule 5) goes to the same folder, a git repository then, as most
projects are. The blocks after it stay there, except those for contributors and those that need a file which only
the repo has.
The same goes for `npm install x` (yarn, pnpm, bun), `go get x` and `cargo add x`, if x is
what a `package.json`, `go.mod` or `Cargo.toml` of the repo publishes (`published.py`): in the
repo npm would also install all that its `package.json` lists and make x fit with it, Go takes x for the module
that the shell is in, and cargo can't tell which crate gets it. In a workspace
(top `package.json`) x can also be a neighbour of the README's package, as npm would link that, unbuilt; not in an example or a private app. The same goes for
`cargo add demo` in a library of demo's Cargo workspace (`demo-derive`), as cargo would refuse the cycle. The project is made as its reader would
(`go mod init`, `cargo init`, and `npm init -y` without the `"type": "commonjs"` that it adds: with only `npm install x`
the reader has none, and `import` works in a `.js` file). A block stays in the repo if another line of it needs that ("or from
source": `npm run build`, `pip install -e .`, `maturin develop`), or if it adds to projects in two languages. A later step
goes back to the repo unless it uses what is in `~/my-project`: a file that the README wrote there, a package
(`npx x`, `node -e`), or the project itself, by adding to it (`npm install y`). After `uv add x` too, `npm install`
and `npm run build` are for the repo again, once an `npm install y` was for the reader's project. `published.py` reads
200 of these files at most, 256 KB each and 1 MB in all: no limit of the README's covers that time. `npx x`
moves only as the README's first step, as npx takes the repo's own, unbuilt x: later
it may be meant to run what the reader built, or in the folder that an earlier step
set up. Not `go get` of a program: that was the way to install it before Go 1.17, and is about no project.
A block that only does that with the repo's own program, or a `go install x/demo` without a version, runs in a
folder with nothing in it. Inside the repo both always work, and its reader would meet what Go says anywhere else. Not
if the README may have its reader stand in the repo or in a project: another step uses the repo's files (behind this
one, only if it isn't for contributors), or the text speaks of a clone, the source, `go.mod`, the project's folder or an
old Go. What Go then says about `go install` is never a failure, as it needs only some project.

Alternatives I rejected:

- **One `subprocess` per block** (Doc Detective's default): loses state, which
  is the core feature.
- **Concatenate everything into one `bash -c`** (Docci): keeps state, but you
  can't time out, report or stop per block, and one bad block poisons the rest.
- **pexpect on a pty**: closest to a real terminal, but prompt detection and
  terminal escape codes make it flaky. Worth revisiting only if many READMEs
  need a TTY.

Likely sources of bugs: the sentinel appearing inside command output (hence a
random nonce), output buffering when reading stdout and stderr, and killing a
background server's child processes on timeout.

**Questions** (`answer.py`). Blocks have no terminal, so a command that asks
something fails, and its error says so (`prompt`, section 4). A reader would
take the defaults: unrot runs that one command again, in a terminal of its
own (util-linux's `script`, in a shell with the same folder and exported
variables, and `set -e`), and presses Enter whenever it has been quiet for 2 s. If it says
that nothing is selected, a space goes first, which ticks the entry under
the cursor. If the command then exits 0, the block goes on after it, and
passes with "after Enter at each question" in its detail (`answered` in the
JSON). Otherwise the first result stands, `couldn't-verify: prompt`: after 5
minutes, 40 Enters (3 in a full-screen program), or the same question for the fourth time (it wants a
real answer; whole lines without a question count as neither), if the command fails, or if it ends with "cancelled" or
"aborted" (Enter meant no). A program that exits 0 at its question doesn't run again: it may have taken the default
already, or made some of its files before its menu, and a second time could undo that or find them there.
A command that changes the shell itself (`cd`, `source`,
`export`), or uses a variable that isn't exported, a function (other than conda's) or an alias (other than for color), isn't tried.
"[Y/n]: Aborted" and "Press Enter to continue... Aborted" are questions, whatever else they speak of (`_LEFT_AT_QUESTION`).
The block's own `read -p "Name: " NAME` prints nothing and exits 1. It runs again in the block's shell, with an
empty line; if the rest then fails, that says nothing, and the block is `couldn't-verify: prompt`. A script
of the project that asks with `read -p` says nothing of it either, as bash prints that question only at a
terminal. If a script that has one exits with 1 and without an error, it gets Enter too, and if that doesn't
help, the first result stands as it was. So it does if none of the script's questions came up, or if the script
says itself that it ends there (`echo "Created .env, start this again"; exit 1`): its second run would pass only for
what the first one left behind. Where Enter means no (`[y/N]`, or no default at all), what the reader says yes to
may not have happened, so what fails later only `may depend` on that step (`said_no`). The same goes for a script
that got no answer to such a question and went on (not `./install.sh -y`), and for one that ran again: what it does
before its question happened twice. A script that goes round its question ("Please answer yes or no.")
would do so for ever: once its last 64 KB are nothing but that, unrot stops it, `couldn't-verify: prompt`.
Known gaps: what the first try left behind can change the second one's course before a question, and a
`read -p "$question"` can't be recognized, so its script doesn't run again.

**Background blocks** (week 2, minimal and port-based): a block whose
*last* command is a dev server (`planner.SERVERS`: uvicorn, gunicorn,
`flask run`, `python -m http.server`, `manage.py runserver`, `npm start`,
`npm`/`yarn`/`pnpm` `dev`/`serve`, `docker compose up` without `-d`,
`jekyll serve`, `hugo server`, `mkdocs serve`, `streamlit run`, `vite preview`, `astro preview`, after env
assignments or a `uv run`/`poetry run`/`npx`-style prefix) runs its
earlier lines as usual, then starts the server in the background inside
the same shell (`{ cmd; } >/tmp/unrot-bg/N.log 2>&1 </dev/null &`), so it
sees the block's `cd`, venv and variables. Job control is on for that one
command, so the server gets its own process group; `setsid` would lose the
shell's functions and unexported variables. The block passes once a TCP
port that wasn't listening right before the launch (after the block's
earlier lines, which may start services of their own) shows up in
`/proc/net/tcp{,6}` on two polls in a row with the server still up (read
from /proc rather than `ss`, so a custom `--image` needs nothing extra). A
server that exits 0 once its port is up put itself in the background, and
passes too. The block fails if the server exits first ("server exited with
N before listening", with N as the block's exit code; for 127, the
missing-tool rule applies) or no port shows up within 5 minutes (`npm run dev`
may install or compile first; it was 60 s until the first full run; "server never
listened", exit code 1), with the tail of its log; what is left of its
process group is then killed. The server keeps running for later blocks
like `curl localhost:8000` and dies with the container. It isn't a job of the shell any more, as a
reader has it in another terminal: a later `wait` isn't for it. Output the README
shows for a block whose server came up isn't compared.

gunicorn listens first and loads the app after that, so it must stay up for 10 s, as a guessed server (below).
Known gap: an app that takes longer to fail passes.

`npm start` and `npm run dev` (yarn, pnpm) may also be a program that ends, or a watcher. If the README gives no address or
port of a server, and the text next to the command doesn't speak of one (`server`, `browser`, `web`, ...), such a
script passes when it ends with 0, as any command does, unless it printed an error (also if its last line only has a
word of one, as in `DB_URL is not set`) or not what the README shows
(the port of a database, such as `localhost:5432`, isn't a server's). If it never listens, it is
`timed out` after the same 5 minutes, or `runs until stopped` (below).

A server that only a port or an address points to (3.2, rule 6) is a guess:
`python seed.py --port 5432` isn't one. If it exits with 0 without listening,
it was an ordinary command: the block passes, and its shown output is
compared. It gets the whole of the block's timeout to listen, and then fails as
`timed out`, "without opening a port". Once it listens it must stay up for 10 s: a `./start.sh` may start
one server and then fail at the second. It still ran as a background job, so
a variable or folder that it set is lost. A port that a job of an earlier
block or line opens only now isn't the server's. Known gaps: a daemon's
port can't be told from the server's own (Gradle's daemon even runs it), and a guessed server that fails later than 10 s
after its first port opened passes.

No list of names finds them all (`python main.py`). So while a block says
nothing, unrot looks for a TCP port that is open and wasn't before the block.
If the same one stays open for 30 s without output and answers HTTP, the block runs a web
server (known gap: or a job with a dashboard that is silent for so long). unrot then does what a reader does: it leaves the server in its
terminal and opens a second one, a new shell in the same folder with the
server's environment (functions, aliases and variables that aren't exported
are lost). If the server is the block's last command, the block passes like
that of any other server. If more commands come after it (`demo serve`,
`demo list`, `curl localhost:8000`), they run in the second terminal, and the block is
what they come to, with the output that the README shows for them. In a block that
only shows ways to start the same thing (`demo serve`, `demo serve --port 9000`,
`demo --help`), unrot stops the server and tries the next way instead, unless a later
step asks the server something. The rest doesn't run, and the block is `couldn't-verify: still
serving`, whenever a second terminal may go another way than the README means:

- it needs what only the first one has, from this block or an earlier one: a variable that isn't
  exported, an alias, a function, a job, `deactivate`, or whatever a sourced file or `eval` set
  (`needs_first_shell`);
- the server got a variable of its own (`PORT=1 demo`), which the new shell would have too;
- it is about folders: a `cd` on the server's own line, or one after it when an earlier `cd` other than
  the one into a fresh clone leaves open where the new terminal should be;
- what has the port may be no server but a test, an install, a build, a training or a login, or shares its
  line with commands that unrot can't tell from it (`demo init && demo serve`).

What fails in the second terminal is `may depend` on the server's line if its error isn't clear, as the
server may be a job that isn't done. In later blocks, a failure is `may depend` too if they use what only
the first terminal has, or if the folder may be why and the first one went to another (`cd web`).
To know which command it is, unrot puts a note of its line in front of each one
(`_note_each`), but not in a block with a here-document. If bash printed an error before
the server, the block fails (step 5). The next blocks run either way.
A command that never ends and serves nothing, such as an animation, is stopped when its time is up,
and the run goes on in a new shell in the same place. What earlier blocks left running stays.
In a loop there may be no command at that moment whose environment can be read: the new shell then gets
the exported variables as they were before the loop.
Some are meant to go on, and only their user ends them: a full-screen program, which is one that switches
the terminal to its second screen (unrot stops it after 30 s without any output, or after 60 s if it goes on
drawing there and installs nothing), and a watcher
(`demo watch`, `demo daemon`, `--watch`, `tail -f`, or a program that says "Press Ctrl+C to stop" or "Watching for
file changes", if nothing before it in the block could have said that). If the output has no word of an error or of waiting for
something, and nothing comes after the command in its block, those are `couldn't-verify: runs until
stopped`: they started (so what came before them in the block worked), and the rest is for the reader to try. Commands after it didn't run, so the
README can't come to `works-so-far` on them. With `--strict` they are `timed out`, like any other.
A command that the README itself stops after at most a minute (`timeout 5 demo`, exit 124) is `runs until stopped` too, also with
`--strict`, on the same conditions, if it printed something or is a server by its name, and isn't a test, a build, a
download or something that waits. Known gap: if commands come after it in its block, they don't run, and it is
unclear.
A Python program that has loaded SDL (pygame, most games) where there is no display draws to nothing, for ever.
After 60 s without output it is stopped, `couldn't-verify: display`, and the run goes on.
Not any other program, nor one with FFmpeg's libraries, which may be at work on a film.
Variables that weren't exported, functions and aliases are lost, so a step that uses one of them, or a wrong
folder, may depend on that block, however clear its error is (`needs_first_shell`, as for a server). Any other clear
error, such as a dead link, is excused only by what the block still had to do.

A port that answers neither HTTP nor HTTPS (with any certificate) proves less: a training run opens one for its
workers. Nor is something that goes on talking surely a server: a job may have a page of its own, too. Such a block
goes on until its time is up, and is then stopped and `couldn't-verify: still serving`. The next blocks run in a new shell.

Only the last command, and only as its own command: a server in the middle
of a block, `cd app && uvicorn ...` or `uvicorn ... | tee` run in the
foreground as written (and are found by their port, as above). A server
from the list that the README itself starts with `&`, also behind `nohup`, keeps that `&`, so a later `kill %1` or
`kill $!` means it, and unrot waits up to 60 s for its port: a crash fails, and the next block finds it up. If it is
still running without a port by then, or ended well, the block passes, as the README goes on at once too. Any other
command with an `&` is left alone, as it may be a worker that never listens, and so is any server with an `&` after
such a command: that one may have taken its port, as another way to start the app, or be an API that it needs. One that ends
because its port is taken, by nothing that unrot knows of and could stop, passes too: a service has it, or a script that
put the app in the background. Decided: ship this and
grow it only if the study shows many READMEs need more. The log directory
belongs to the image's user (`/tmp/unrot` holds the block files and is
root-owned), and the server's output never reaches the shell's pipe, so
it can't mix into later blocks' output.

### 3.4 Checker

Decided:

- **Exit code always.** Non-zero = `fail`, with the README line of the failing
  command, unless the README shows that it fails (below).
- **Output only when the README shows it** right after the command (prompt
  style blocks, or an untagged/`text` block immediately following). Before
  comparing, mask versions (`1.2.3`), paths, hex ids, timestamps and
  durations on both sides, normalize whitespace, then compare line by line.
  The README's shown output must appear in order in the real output; extra
  real lines are allowed (progress bars, warnings).

Decided: when exit code is 0 but shown output doesn't match, the verdict
is `fail: output differs`, with a small diff. That is the most likely false
positive in the study, so those failures get extra manual review.

**A failure that the README shows is a pass** (Dec 29): a linter's findings, or what a program says of a typo. The
block passes with the detail `exit 1, as the README shows`, and the run goes on, also with the block's next command,
as a reader would (`retry._as_shown`, before unrot installs a tool, stops a server or presses Enter). What comes after
it is judged as ever, by its own output alone if it fails. The rule is narrow, as a pass can hide a mistake:

- What the README shows right below that command has to be there, compared as above, and end the output. No other line
  may speak of an error, so nothing went wrong that the README doesn't show.
- It has to say that something is wrong (a word such as `error` or `not`, `a.md:3`, `✖`, a "usage:"), in more than
  words that any failure has (`Error`, `exit status 1`). A command that prints what is shown and then dies without
  a word still fails, and so does one that says that it goes on (`not found, using the defaults`).
- That a module, a script of `package.json` or the Python file itself isn't there, or an option or a command unknown, counts
  only if the README speaks of an error (or a typo) in the heading or right around the block: a tool that fills in the
  output may have pasted it by mistake.
- Or `echo $?` comes next (or behind a `;`), and the README shows the right number, as its output or as the only one in its
  comment (`# 1`, not `# 1 if there are problems`). If the README shows no other output, the command must not have ended with a traceback (nor Node.js's, Go's or Rust's), a missing file, an
  unknown option, or an error that asks for something that only the reader has.
- An output fence counts only for the block's last command, if those above it do no more than `cd`, `export`, install or
  activate: it may show what another one printed.
- Never for an install or a build, a server, a step that ran out of time or memory or ended the shell, exit codes 126, 127
  and 129 to 192 (no program, or a signal), an error of bash's own, or output that was cut off.

**A program that only prints its help passes, too**: called without a command (`demo`), some exit with 1
or 2 where others exit with 0. If nothing else was asked of it, the output is its usage with the list of its commands,
no error, and at most its name and version above that, the detail is `exit 2, but it only printed its help, as it got no command` (`retry.only_its_help`).

Built in week 2 (`check.py`, pure functions; `planner.prepare_all` decides
what counts as shown output):

- **Prompt blocks:** the non-prompt lines after each command, in order.
  The step runs as one script, so all shown lines of the block are checked,
  in order, against the block's whole output. Lines that look like comments
  (`# ...`) aren't compared. Nor is what a command prints that is shown with input
  (`demo> list`, `>>> 1+1`, or `$ node` with anything below), also not what it says before that: it gets no input here, and no terminal.
  A `^D`, alone or right behind a text, shows that what stands above it was typed (`$ cat > x.txt`). The file is then empty here, so nothing below
  is compared either.
- **Output fence:** a fence with no language, or `text`, `txt`, `output`,
  `plaintext`, `stdout`, or `console`/`shell-session` without prompts, right after a
  runnable block with no shown output of its own. Only blank lines, or one
  short lead-in ending in a colon (at most 80 characters) that announces
  output (`Output:`, `**You should see:**`, not `Tell it what you want:` or
  `Add:`), may sit between them: not a heading, a second paragraph, a rule, a
  list item, a quote, a table or HTML. Nor may the fence be a drawing of
  folders (`├── src/`), unless "Output:" is right above it or the command is
  `tree`: it shows what the command made. The fence is then listed as
  `skipped: output shown for line N`. Not below a block that prints nothing (`cp a b`, `cd x`). A fence that is skipped as another OS,
  another install option or usage syntax isn't output, unless its lead-in
  says so (`Output on macOS:`).
- **A `json` fence isn't compared**, also right after a `curl` or a `demo --json`, so a pass says nothing
  about it. Its values (ids, times, counts) differ from run to run, comparing only its keys would miss a wrong value,
  and such a fence is as often a config or an excerpt as it is output.
- **A block that stops before a line that can't run here** (3.2) is compared
  only with the output shown above that line.
- **Installers aren't compared** (`pip install`, `npm install`/`ci`/`i`,
  `apt-get install`, `cargo install`, `uv sync`, `poetry install`, ...):
  which packages and versions get downloaded changes with every release, so
  their shown output is illustrative. In a prompt block only that command's
  output is dropped. A block takes no output fence if its last command is an installer, or if it has one and ends with
tests (how many pass changes all the time). After `pip install demo`, `demo run`, the fence is what `demo` prints.
- **Masks** (both sides): absolute and `~/` paths (not URL paths), UUIDs,
  dates and times (ISO, `Dec 21`, `27 December 2026`, `12:30:05`, a weekday only beside a date), a year (2010 to
  2039) after `year`, `date`, `copyright` or ©, durations (`0.12s`, `3 ms`,
  `1m2s`), sizes (`62 kB`), versions (`1.2.3`, `v1.2`, `1.2.3rc1`) and hex ids
  (7+ characters with a digit and a letter). Whole numbers are compared. `0.95` isn't: it may be a version
  (`demo 1.4`), and of the READMEs that show such a number most show a time, a speed or a score that changes from
  run to run.
- **Skipped shown lines:** `...`, `…`, `[...]`, and progress bars or meters
  (`━━━`, `40%|###   | 4/10`, `[===>  ]`, `eta 0:12`, git's `Receiving objects: 100% (7/7), done.`), which a
  run without a terminal never prints.
- **A part that the README left out** (`a.txt, b.txt, ...`, `{"a": 1, ...}`, `Once upon a time ...`) matches anything
  but the word of an error. Only behind a comma, or behind a space at the end: `Loading...` is what a program prints.
- **Help texts** (a block that only runs `demo --help` or `demo x -h`, with a
  "usage:", or a line "Usage", on both sides) are compared by the options and commands they list,
  each under any of its names. They only count where a help text lists them (or, for options, in
  its usage), not as a word of a sentence.
  Order, wrapping and wording change with the version, the terminal and the
  library, and a reader loses nothing by it. An option that is gone still
  counts.
- **`man`**: Ubuntu's image has no manual pages, and a program in its place that says so and exits 0, whatever it is
  asked for. Such a block is `couldn't-verify`, and only what it shows above the first `man x` (or `git help x`) is compared.
- **Truncated output** (the runner keeps the last 64 KB per block): shown
  lines may have scrolled off. The first kept line that is also a shown line
  says where in the shown output the kept part starts; shown lines before it
  are skipped, and all lines after it must follow in order as usual. If no
  shown line is in the kept part, the output can't be checked and the block
  passes on its exit code.
- **Diff:** the first shown line that wasn't found (its README line is the
  failing line) and up to 5 real lines from where the search for it started.

### 3.5 Reporter

- Terminal: one table, one line per block: README line, action, verdict,
  reason.
  Three or more that wait for the same step are one line, the first one's, with the README lines of the
  others (at most 30): nobody can do anything about them before that step works. Below it, an error that several
  steps end with is printed once, with all their lines. The Action's page does the same. The counts and
  `--json` have every block.
  A pass only says that the commands ended well. So when nothing went wrong, the table ends with the last line that
  each passing block printed, and so does the page of the Action's run.
  Left out are what installers and `git clone` end with, as the pass says that already, npm's notices and the
  commands that it repeats, frames, and unrot's own request to a server: in 739 of 938
  recorded runs those were all that there was.
  `--show-output` prints the last 20 lines of every passing block, whatever the result. A line of more than 500
  characters is cut in the middle, here and in the Action, not in `--json`.
  Below the output of a step that ran out of time stands the option that gives more. The advice to put a comment above a block
  says how far to indent it: at the left margin it would end a list, and what follows in there is then no code block, or
  another one.
  **Whose code failed.** If the output of a step with an unclear error ends in a Python traceback whose last frame
  outside of libraries is a file of the repo, or a module of its installed package, the report names that file and line
  (`raised_in` in the JSON), as the place to look first, and says that it can be a bug there, something that the
  README leaves out or gets wrong, or unrot's container. Not for a file that a command of the README names as its output.
  Only for errors that a mistake in code raises
  (`TypeError`, `AttributeError`, `NameError`, `IndexError`, `AssertionError`, `FileExistsError` and the like):
  most others, such as `FileNotFoundError` or a `ValueError`, are about what the code was given, and the README may
  well have given it. The verdict stays the same.
  **Notes for the owner** (`advice.py`), also in `unrot plan`, never a verdict: a paragraph of the text whose lines are
  all commands, so that its code fence may be missing (in 4,382 READMEs from PyPI: 3, all of them right);
  steps that couldn't find a file, and may have failed only for a blank above them, only for a local folder (that
  they come after it isn't enough: in about 40 of 45 recorded runs they failed for something else); and
  the project's last release that was tested, if a step failed or its error isn't clear, and the README had installed the
  project from PyPI, npm, crates.io or with `go install ...@latest`: what only the folder has isn't in there. Only for a
  local folder, and not if the README also installs or builds what is in it; and
  `python -m venv` in a README that never says `python3`, only for a local folder, too: Macs, Debian and
  Ubuntu have no `python` there, and unrot's container has both.
- `unrot plan`: the planner's decisions, one line per block (README line,
  language, action, reason), without Docker. `--json` prints them as one
  object: `schema`, `unrot`, `target`, `readme`, `start_in_repo`, `notes`, and
  `blocks` with `index`, `start_line`, `end_line`, `lang`, `info`,
  `headings`, `in_prose`, `action`, `reason`, `left_out`, `files` and `script` (null if
  skipped). The exit
  code is 0, or 2 if unrot itself fails: a plan has no verdict.
- `unrot run --json`: the results, which the study consumes. stdout
  holds one JSON object and nothing else (progress stays on stderr):
  `schema` (1; bumped only for a breaking change, new keys may appear any
  time), `unrot` (version), `target` (`kind` github/local, `slug`, `path`,
  `ref`, `sha`; for a folder of a bigger repo, `path` is the folder's, the others the repo's), `readme`, `verdict` (fail, couldn't-verify, works-so-far, pass, or
  none when nothing ran), `sure` (of a `fail`: true for "broken", false for "probably broken", section 4), `exit_code`, `duration`, `notes`, and `blocks`: one entry per code
  block with `index`, `start_line`, `end_line`, `lang`, `info`, `headings`,
  `in_prose`,
  `left_out` (lines of the block that weren't run and why, as in `plan`; the
  table shows them too), `files` (`name` and `line` of the code that was written
  to a file for it, 3.2), `status` (pass, fail, couldn't-verify, skipped, not
  reached), `detail` (the table's column, which says some of the words of `reason` more plainly), `command` (the one that failed, also in a step that then couldn't be verified, or null),
  `skip_reason`, `reason`, `missing_tool`, `server_error`, `line` (README
  line a failure, or a step that can't be verified, points at), `exit_code` (also of a command that fails as the README shows,
  though the step passes, 3.4),
  `evidence` (of a failure: `clear` or `unclear`, section 4) and
  `evidence_reason` (what shows it), `sure` (whether that kind of error is rarely unrot's mistake, section 4), `bad_line` (for `printed an error`: the line that shows it,
  section 4), `for_contributors` (the steps that a `pass` may leave out, section 4), `supplied` (how a block that lacked a tool did once unrot had installed it:
  `status`, `detail`, `reason`, `line` and `output_tail`, else null), `timed_out`, `shell_exited`, `duration`, `port` (a background dev server's port, else null), `answered` (a command got Enter for an answer, 3.3), `output_diff` (for `output differs`: the missing shown line and nearby real lines) and `output_tail` (last 50
  lines, at most 8000 characters, control characters stripped). Beside `notes`, `only_installs` says
  that a `pass` (or `works-so-far`) only proves the install, and `import` (`module` and `error`, or null)
  what importing the package came to (section 4). `broken_ways` (`line` and `why`) are the other ways to install that can't work, and
  `wont_start` (`program`, `module` and `error`, or null) is a program that no step ran and that can't be loaded (both section 4). `ai` is what the AI check found (3.6), null without `--ai`. When unrot
  itself fails (exit 2), stdout is `{"schema", "unrot", "error",
  "exit_code"}`. Both the table and the JSON render from one `RunReport`
  (`report.py`).
  `reason` says why a block failed or couldn't be verified, as one of a
  fixed set of words, so nobody has to parse `detail`: `exit code`,
  `timed out`, `shell exited`, `output differs`, `server error` (what
  happened is in `server_error`), `README timeout`, `assumes a tool` (its
  name is in `missing_tool`, which is also set with `exit code` when the
  README does say how to install the tool), `install by download`,
  `installed further down`, `needs a new terminal`, `needs an active virtual environment`, `another product` and `another Python version` (the
  same), `another Node.js version`, `SSH key`, `can't start`, `no such option or command` (of a line that wasn't run), `no such package`, `never works`, `unclear error`, `printed an error` and `may depend on an earlier step`
  (what went wrong is in `detail` and the other fields), or for a step unrot
  doesn't run `placeholder`, `secret`, `GPU`, `needs Docker`, `needs your
  file`, `opens an editor` or `other OS`. `still serving` is a server on `port` that the plan
  didn't see coming and that kept something else from running (3.3), `runs until
  stopped` a watcher or a full-screen program. `checkout without branches` is a `git pull` or
  `git checkout x` that fails because CI checked the repo out shallow or on no
  branch. `your copy` is a git command that stops at what a new clone doesn't have (section 3.3). `secret`, `GPU`, `needs Docker` and the
  other reasons of `needs.py` (`display`, `prompt`, `root`, ...) can also come
  from a failed command's error (section 4); then `exit_code` isn't 0. Null
  for any other status.
  `README timeout` is a block that `--total-timeout` cut off, or, with `timed_out` false, one that
  never started because that time was used up. `timed out` is a block that used up its own. A new reason may be added without bumping `schema`.
  File names that aren't UTF-8 have the bad bytes replaced, so the JSON is
  always valid.
- GitHub Action: runs `unrot run` and emits
  `::error file=README.md,line=42::` (or `::warning`) annotations, so failures show up on the
  exact README line in the PR diff. Decided: annotations only for the
  MVP (and, since Dec 27, the run's page); a sticky PR comment can come later. It must be a composite action
  on a Linux runner (a `docker` action has no Docker socket), and it should
  check out with `persist-credentials: false`. Built (week 2): `action.yml`
  at the repo root sets up uv (pinned by SHA) and runs
  `uv sync --no-dev --locked`, then `uv run --no-sync unrot run
  --annotations`, both with `--project "$GITHUB_ACTION_PATH"`, so the action's ref pins unrot and, through `uv.lock`, its
  dependencies (the build tools too, by `build-constraint-dependencies`); the environment goes to `$RUNNER_TEMP`, not into the
  checkout. unrot runs in the background of the script, which passes a cancelled job's signal on to it, so that
  the README's container doesn't stay behind on a self-hosted runner. Inputs (`path`, `file`, `block-timeout`, `total-timeout`, `strict`) reach
  the script only through env vars. The `exit-code` output tells a broken
  README (1) from unrot failing (2). `--annotations` is an explicit flag,
  not switched on by `GITHUB_ACTIONS=true`, so unrot's output in someone
  else's CI job stays what they asked for. After the table it prints one `::error` per failed
  block, on the line the table blames, with the last 5 output lines (the
  diff instead, for `output differs`); an unrot error (exit 2) gets one
  `::error` with no file. The file is relative to `GITHUB_WORKSPACE` when
  the target is inside it. A block that went wrong without showing whose mistake it is (`unclear error`,
  `printed an error`, `assumes a tool`), or in a contributor's step (`exit code`), gets a `::warning` on its line. Not-reached and skipped blocks and all other
  couldn't-verify ones, `may depend on` above all, get none, but a README where nothing could run gets one `::warning`. `--annotations` also adds
  the report to the run's page (`$GITHUB_STEP_SUMMARY`, `summary.py`), so that a green job
  says which steps weren't verified; text from the README or the container is written there as character references. Everything README- or container-controlled in a command is escaped (`%`, CR, LF; and `:` `,` in properties) and control
  characters are dropped, so it can't end the command and start another;
  messages over 4000 characters keep their start and end. CI runs the
  action (`uses: ./`) on a passing and a failing fixture README and checks
  the exit codes and annotations. With `--json`, annotations go
  to stderr (the runner reads workflow commands there too), so stdout stays
  pure JSON.
- Exit codes: `0` no block failed (all passed, some couldn't be verified, or
  nothing could run), `1`
  the README is broken or probably broken (a block failed, or the README ran out of time),
  `2` unrot itself couldn't do the job (bad target, no Docker, image build
  failed, a bug). CI and the study key on these, so `1` never means
  anything but a README that failed.
- Escape sequences, control characters and those that reorder text on screen
  (U+202A to U+202E, U+2066 to U+2069) in output and README text are
  stripped before printing, so a block can't rewrite the user's terminal or
  inject GitHub workflow commands. The runner also takes the older
  `##[command]` form, in the middle of a line too (checked in its source,
  Dec 22), so `##[` is printed as `## [`, and as `##\u005b` in the JSON.

### 3.6 AI check (optional)

With `unrot run --ai`, Claude takes a second look at a README, but only when
the rules' verdict is `couldn't-verify`. It is no way around weak rules: the
verdict, the exit code and every number about unrot's accuracy come from the
rules alone, and the AI's answer stands next to them, marked as AI.

- **What it does.** Claude (`claude-sonnet-5-6`) gets the README, what each
  block did and the end of its output, and can list, read and search the
  project's files. It can't run, fetch or change anything, so a README that
  talks it into something gains nothing.
- **What counts.** At most one finding, never more than "probably broken". It
  needs a README line, a reason and a quote as proof. unrot checks that the
  line is a shell command for users (also one in a sentence or a table), and that the quote stands in
  the README, the output or the file it names. If not, the finding is dropped.
  Python and other code examples are left out: in a trial those findings
  often didn't come back when asked again.
- **What leaves the computer.** The README, the end of each block's output and
  the files Claude opens go to Anthropic; unrot says so before it asks. Files are only those
  git tracks, as they are on the disk, never through a link, without those that usually hold secrets
  (`.env`, private keys) or that git-crypt or transcrypt encrypts. If the README in your own folder is a link to a file outside that list, nothing is sent.
  Well-known kinds of keys are blanked in all that is sent. What git ignores isn't
  copied into the container, but a command can print what a `.env` holds that git doesn't ignore, or in a
  folder without git: its values are blanked in the output too. With more than 2000 values, 5 MB of `.env` files or 200,000 folders, Claude gets no
  output at all, and the report says so (`files.py`).
- **What can still leave.** Another secret that a command prints is sent, and so is one in a tracked file or
  the README if nothing gives it away. So is the README of a folder that you name and that is itself a link. Not recognized: Telegram bot tokens; keys of crates.io, NuGet, Mailgun, Twilio and other
  services with no well-known beginning; a private key whose line breaks
  are written as `%0A`, `&#10;`, `<br>` or `$`; an AWS secret key without its name right in front; a password in a
  URL with a `/` in it, if it starts with a number, has `//` in it, or the user name has a dot; one with a `$`, `{` or `<` in it; a token as
  the user name with an empty password. Of a local `.env`, these values
  are not blanked in the output: shorter than 8 characters; only letters or only digits, unless the name
  has PASSWORD, SECRET, TOKEN, KEY or the like as a word of its own; common words such as `postgres`; in a value
  of several lines, a line shorter than 8 characters, if something stands before each line; written as `KEY: value` in a comment (that is mostly prose: `# Note: ...`);
  a default (`${KEY:-value}`), a value below its name (`KEY: |`), or one set in another way than `KEY=value`, `export KEY=value` or `KEY: value`.
- **The key.** Only from the environment variable `ANTHROPIC_API_KEY`, and only
  with `--ai`. unrot takes it out of its environment first, so it isn't passed on to git, Docker or
  the container, and it isn't saved or printed. (On Linux another program of the same user can
  read what a process was started with.) Without a key,
  `--ai` stops before anything runs. All of that is in `take_key`, so another
  way to give a key can be added there.
- **Cost.** At most `--ai-limit` dollars per README (default 0.50). Before each
  request unrot works out the most it can cost, with nothing cached and the longest reply, and
  doesn't send it if that goes over. The report shows the cost, from the token
  counts the API returns. A request whose reply got lost may have cost
  something too: the report shows that apart ("up to $0.28 more for replies that got lost"), and it counts in full toward the
  limit. A busy API is asked twice more, also for the token count.
- **The container** is gone before Claude is asked: what the README left running doesn't go on meanwhile.
- **When it goes wrong** (no network, a refused key, the limit, 15 minutes, Ctrl-C), the report says
  "no answer" and why, and the rest stays as it is.
- **When it isn't asked** (the rules had an answer), the report says so. With `--strict` that is nearly
  always: an unclear error is a failure there.
- `ai` in the JSON: `model`, `status` (`problem`, `no problem`, `no answer`, `not asked`),
  `line`, `reason`, `source` (`README`, `output` or a file), `quote`, `note`
  (why there is no answer, or why Claude wasn't asked) and `cost_usd`.

- **GitHub Action.** `ai: true` with `anthropic-api-key` from a repository
  secret. The key is passed on to unrot only, not to what installs it.
  A mistake in the AI inputs, or no answer from Claude, is a warning too. A finding is a
  `::warning` on its line and doesn't fail the job. Without a key, as in a
  pull request from a fork or Dependabot, the action says "AI check skipped: no key" and goes on.
  It must never be run on `pull_request_target`, where a stranger's README
  would run next to the repository's secrets. Without `strict`, Claude is asked about an unclear error in
  every run; with it, that is a failure and Claude isn't asked.

Anthropic's Python package is an optional dependency (the `ai` extra).

### 3.7 A corrected line: `unrot fix`

`unrot fix` runs the README as `unrot run` does, and if a step fails, looks for a corrected line. It only
proposes one that it has seen run, and never changes the README. No AI: fixed rules (`fix.py`).

- **Which step.** The first that failed. Without `--strict`, else the first with an unclear error: a line that
  repairs it shows whose mistake it was. A step that timed out, that ended without a command to blame or whose
  output differs from the README's has no rule. If nothing fails, a step that `unrot run` didn't finish because
  it names a file that isn't there counts too, if the project has one of that name elsewhere, or a similar one
  beside it (`misplaced`). That is always a guess, and not mentioned as a failure if no guess runs.
- **Where proposals come from.** The end of the output, and questions to the container that the step failed in,
  while it is still there: a program's `--help`, where the project has a file, which package has a missing
  Ubuntu file (`apt-file`), an extra of the installed package that has a missing module, PyPI, the branches of a
  repository. The rules are for mistakes in the README itself: a wrong folder, name or option, an install or an
  environment that is missing, what the error says to do. An older Python comes later.
- **Packages that moved on** (`_moved_on`). If the error comes out of an installed package, or says that it lacks a
  name, unrot asks PyPI which version of it was the newest when the project's installed version came out (else at
  its last commit). If the one installed now is a later major or minor version, it proposes that limit:
  `mcp<2`, `click<8.2`. The name comes from what is installed, so it's never a stranger's. The line goes into the
  environment that the program runs in (`uv tool install --with`, `pipx runpip`, `uvx --with`). It's no
  guess, but the lasting repair is in the project's dependencies, and the reason says so.
- **One thing after the other.** If the command then fails with another error, the rules look at that one in
  the second container, and the next try has both corrections. A try is a try: 5 in all.
- **Guesses.** A similar name or one of several places is a guess. Guesses come after all other proposals and
  are printed as "did you mean".
- **How often it helps.** Rarely. Measured twice on Dec 31, 2026, each time with the rules frozen before, on broken
  READMEs of random PyPI projects that they had never seen. First 32 READMEs: 3 right lines, 1 wrong guess, nothing for 28.
  Then, with the rules for packages that moved on and for one thing after the other, 17 more: 1 right line, 1 wrong,
  nothing for 15. So 4 of 49. (On the first 32 the newer rules find 10, but they were written after seeing them.)
  Of the 15, 4 can't be repaired by any README line, 2 need a newer Python, and the wrong one put Ubuntu's `apt-get` into a
  block for Macs too: such a line has a note since then. Claude agents judged this, no person.
- **Never proposed:** what makes an install less safe or hides an error (`--force`, `--break-system-packages`,
  `--insecure`, `--passWithNoTests`), what may delete something (`reset`, `--overwrite`, any
  option for what "already exists"), a file of the tests, the opposite of what the
  README says (`--cache` for `--no-cache`), a value that the reader has to fill in, and a package only because
  it's called like the missing module: anybody can take such a name on PyPI. So only packages from a
  list, or that the project's own files name, and its own only if PyPI's page of it links to this repository.
- **Where the line goes.** An added line is always one of its own. `cd demo && pip install .` is split for that:
  in `a && b && c`, bash's `set -e` goes on after a `b` that fails, and the test would call it repaired. An option
  isn't added to a command with `|` or `&&`, as it may be the other command's.
- **The test.** Each proposal goes into a copy of the README's text, which is planned and run from the start in
  a new container, with the same options. It helps if the command now passes, or fails at nothing before a later
  line, and no step that went well before is worse now. If it stops at what only the reader has (a key, a GPU, an answer
  to its question) or at a time limit, it "gets past the error". Output that differs from what the README shows is said. Another error at the same command doesn't count. A copy whose script does the same as
  before isn't run. Where the file itself can be named, that is tried before a `cd`. `cd` to a folder that exists always works, so if something goes wrong after a new
  `cd`, the next proposal is tried too, and the best one shown.
- **Limits.** One correction per run, 5 tries, 30 minutes from the first failure on. The first proposal that helps
  ends the search, but of guesses all are tried, as several may run. What was left out is said, and so is a try
  that broke off, by Docker for example: it says nothing about the line.
- **It runs isn't it is right**, and the output says so each time. Hence a person decides.
- **Exit code** and `--json` are those of `unrot run`. The JSON also has `fix`: null if there was nothing to
  correct, else `line`, `command`, `error`, `not_tried` (a number), `broke_off` (why a try did) and `tries`, each with `line`, `remove`, `add`,
  `why`, `guess`, `result` (`works`, `past the error`, `still fails`) and `then`, what goes wrong next.

## 4. Verdicts

Decided: three verdicts, always with a reason.

| Verdict | Example reasons |
|---|---|
| `pass` | exit 0, shown output matched; exit 1, as the README shows |
| `fail` | exit 1 at README line 42; output differs; timed out; shell exited; assumes a tool the README doesn't install; can't start; no such package; no such option or command |
| `couldn't-verify` | placeholder, secret, GPU, needs Docker, needs your file, opens an editor, other OS, SSH key, display, prompt, needs your device, needs your Git repository, needs your project, needs your conda environment, rate limit, root, systemd, folder already there, another product, another Python version, another Node.js version, no network, no build for this machine, out of memory, out of disk space, install by download, installed further down, port taken, runs until stopped, noted by hand, unclear error, printed an error, may depend on an earlier step |

`SSH key`: a `git clone git@github.com:...` is never intercepted, so real git
runs and fails, as it would for a new user. The block is `couldn't-verify:
SSH key` when the failing command (bash's failing line with its continuation
lines, or the block's last command if bash names none) has a git
`clone`/`fetch`/`pull`/`push`/`submodule`/`ls-remote` in it **and** ssh's own
error is in the output (`Permission denied (publickey)`, `Host key
verification failed`, `ssh: ...`; or git's `Could not read from remote
repository` when the line names an SSH URL). So `cd missing && git clone
git@...` and a bad git option stay `fail`. An installer (`pip install
git+ssh://...`, or `-r requirements.txt` with such a URL in it) counts too when
ssh's error is in its output: it runs git itself. Timeouts and `exit` are never
reclassified.

**What the error says is missing** (`needs.py`). Decided (Dec 21): the
planner can't see every need in the README (3.2), so each failure is checked
again after the run. A failed command is `couldn't-verify` when its own error
names something only this machine lacks:

| Reason | Errors such as |
|---|---|
| `secret` | `KeyError: 'OPENAI_API_KEY'`; `Unable to locate credentials`; `Not logged in`; ``run `demo login` `` |
| `GPU` | `Found no NVIDIA driver`; `Torch not compiled with CUDA enabled` |
| `needs Docker` | `Docker daemon is not running`; `docker is required but was not found` |
| `another product` | `'claude' not found in PATH`; `No such file or directory: 'claude'` |
| `display` | `no display name and no $DISPLAY environment variable` |
| `prompt` | `EOF when reading a line`; click's `Name: Aborted!`; a question without a line end as the last thing of a script that exits 1; Node.js giving up behind the last entry of a menu; `Provider [1]:` as the last line, below numbered choices; `/dev/tty: No such device or address`; `could not open a new TTY` |
| `needs your device` | `could not open port /dev/ttyUSB0`; a line that starts with `no device found`; no connection to `192.168.1.20` |
| `needs your Git repository` | a tool's `Error: Not a git repository`; pre-commit's `are you in a Git repository directory?`. Not git's own `fatal: not a git repository`, which may be the README's mistake |
| `root` | apt's `are you root?`; `must be run as root` |
| `systemd` | `System has not been booted with systemd`; `Failed to connect to bus` |
| `needs your project` | `'go get' is no longer supported outside a module`; ``cannot add `demo` as a dependency to itself`` |
| `needs your conda environment` | `EnvironmentNameNotFound: Could not find conda environment: x`, if the README makes none |
| `folder already there` | git's `destination path 'x' already exists`: the README shows two ways to clone, or unrot started in the repo |
| `rate limit` | `API rate limit exceeded`; `429 Too Many Requests`; `RateLimitError: ...` |
| `out of disk space` | `write error: No space left on device`; `[Errno 28] No space left on device`; apt's `You don't have enough free space`. Only as the end of an error, not in a sentence about it |

And whatever the error says, a block that exited with a failure (not one that
timed out) while the kernel killed one
of its processes, or the whole container, for the container's memory limit (3.3)
is `couldn't-verify: out of memory`: the limit is unrot's, not the README's. If
that took the shell with it, the run stops there.

A wrong match would hide a broken README, so only the last 15 lines of the
output count, or the last exception of a Python traceback; warnings don't;
and in a pytest or unittest run every failure must have the same reason (from
each test's own section if pytest cut its summary to the terminal's width; if
they can't all be read, it stays a `fail`). Nor does it apply, or `SSH key`,
if bash printed an unhandled error for an earlier line of the block (`cd
samples && ls`, no such folder): that line is then the one reported. A
missing module, file, argument, option or system library stays a `fail`, and so
do a repo that
is gone (git asks for a password then), a password the reader makes up, a
refused connection and a timeout (but see `no network`), and an `exit`. If npm, make, Python or the shell says that
the script, target or file that the failed command itself names isn't there, only what comes from that line on counts:
"docker not found" above it is from an earlier command, such as `demo doctor` (`needs.own_output`). Not if one of the
earlier commands may have been meant to make it (`demo init`, `./configure`), or names that file. Known gap: other output isn't tied to
the line that printed it, so if `python chat.py || true` says that a key is
missing and a later line fails for another reason, without an error from
bash, the block is `couldn't-verify: secret`; and of other test runners
(`node --test`), only the last lines are read. Of a Node.js program that died (`Node.js v26.1.0` stands below
its stack), what it threw is read too, however long the stack is. Every failure left is reviewed
before the study counts it (section 7).

After a `couldn't-verify` block, whether the planner stopped it or a failed
command needed something missing here, the run goes on. A later block that passes is a `pass`. One
that goes wrong (including a timeout, and `--total-timeout`
running out) is `couldn't-verify: may depend on line N`, with what happened
in parentheses and N the line where the trouble began: the last one that couldn't be verified for a reason of its
own and may have left something behind. What the command itself says comes first: a missing file that it names and that
no step left undone names, too, is quoted before "may depend on line N", and an address of its own that can't be
resolved is an `unclear error`, without any line N. A skipped `demo count path/to/file.txt` only tells something
(`evidence.only_tells`), so it excuses nothing, and a later failure is an `unclear error`, or a `fail` if it is clear.
The run goes on
after that too, unless the shell is gone or the time is up. A clear failure
(below) that none of the steps left undone could cause stays a `fail`: a
package that isn't on PyPI doesn't appear because an API key was set. Where all
that was left undone is setting keys, a script, folder or make target that isn't there (not a file that a target needs, like `.env`) doesn't depend on that either,
unless a command other than an install worked since then (it may only have warned that it has no key, and made nothing): it
is an `unclear error`, and a `fail` with `--strict`. If a planned stop has commands before it, those run first, and their
failure is a `fail` like any other. A README where nothing can run needs no
container.

`assumes a tool the README doesn't install` (for example `poetry` with no install
step) has its own reason, so the study can count it separately. It is a `fail` with `--strict` only: otherwise
`couldn't-verify`, or what the step came to with the tool if unrot could install it, and a note names the tool.
If a step further down installs it, the detail names that line.
It applies when a shell said `<tool>: command not found` about the failing
line, not another one (a `sh -c`, script or `env` message, which names no
line of the block, counts if the block ended in 127, or make said `Error 127`
right after it; sudo's if it is the last output), and nothing in the README above the failing command, in code or
prose, installs the tool: no `<installer> install <tool>` (pip, pipx, uv
tool/pip, conda, brew, apt, npm, yarn, pnpm, cargo, go, gem, ...), no `curl
.../<tool>... | sh`, and none of a small list of per-tool hints in
`verdict.py` (astral.sh/uv, install.python-poetry.org, rustup.rs, nvm,
corepack, ...). Any mention counts, also in a skipped block or one for
another OS (`brew install uv`): the README does say how, and the plain `fail`
reason is the safer mistake. Otherwise it's the usual `fail` reason. A typo
(`pyhton`) gets this reason too; it can't be told apart from a tool.

`install by download`: a missing tool that nothing in the README installs by
command, but that the README above links to as a release file named after it
(`[Linux](https://github.com/o/tool/releases/latest/download/tool)`), is
`couldn't-verify`. The README does say how to get it, in a step that is a
click. A link to the releases page alone doesn't count: most are a badge or a
changelog.

More kinds of missing things are `couldn't-verify` (Dec 24):

- `another product`, or `needs Docker`: what the README adds to, which its reader
  has already (`claude`, `codex`, `ollama`, `kubectl`, `vim`, `docker` inside a
  Makefile, ...; the list is in `needs.py`), or a cluster's `module load`. So is any program that a command says it can't find
  (`tmux is required but not installed`, `No such file or directory: 'sbatch'` from Python's
  `subprocess`, no answer from PostgreSQL's server), if the README's text speaks of it, and not only
  to compare (`faster than rg`). Of `x is not installed` alone that holds only for the products above:
  it may be a Python package that the project's own install left out. The same for a command that
  isn't found (`x: command not found`), if the README tells the reader to have `x` or links it, never
  installs it, and `x` can't be the project's own. If the README
  never does, or it is one of the tools that a README should say how to install, or only macOS has it
  (`say`), it stays unclear. "Failed to connect to Blender" or "Ollama is unreachable" may mean a server of the
  project's own, so it counts only if the README tells the reader to have that program and starts no server.
- `needs your device`, `needs your Git repository`, `needs your project` and `needs your conda environment`, which only
  the error shows.
  Not a repository or a project in a folder that the README has the reader make (`mkdir x` or `demo init x`,
  `cd x`): then it leaves out a step.
- `needs your file`, also when only the error shows it: a data file by its name
  (`scan.vcf`), a blank (`demo show IMAGE`, but not `BUILD`), a device (`/dev/ttyUSB0`), a file that `curl -F x=@a.pdf` can't read, a path in the reader's home folder or on their disk (`/media/x/y`), a project of theirs (`cd my-app`), or a file or
  folder that an installed tool is given (`demo build talk.md`, `demo check chapters/one.md`, but not the
  program in `go run ./cmd/demo`, unless Go code with `package main` is above it), that no
  command above makes. Not one more than a folder down, or in a folder that projects have themselves
  (`examples/`, `src/`, `prompts/`, ...), and no path or project after a `demo init`, which should have
  made it, nor `cd my-app` right after a `git clone`. Nor
  if a line below is cut off from the command, where a backslash is missing. A script or a
  settings file may be a part of the project that is missing, so it stays unclear. But code that a tool is given
  (`demo check intent.py`) is the reader's if they have no copy of the project, and `script.sh` or `snippet.cpp`
  always is, unless a command above names it (`demo new intent`). What the README tells its reader to write
  ("Save this as `talk.dat`:") and unrot didn't is theirs, too. If a program says only that it has no configuration
  file, so are the settings that the README tells its reader to create, or that a program makes which it names in the
  same paragraph and unrot didn't run ("run `demo-login`. It will generate a `demo.ini`"), but not "Demo creates a
  `demo.ini` on its first run". `~/code` is theirs, too, unless the error is about a word that the program doesn't
  take ("unexpected argument").
- `placeholder`, also when only the error shows it: `demo list DATABASE`, if the error or the command says before it
  what the word stands for ("file 'DATABASE' does not exist"), and `'PATH_TO_FILE'` in quotes. So is `my-package`, in the README of
  any other project, if the error says that it isn't there, and no command so far makes something. `demo quote AAPL` may
  mean just that, and so may `TASK-ALPHA`, but `TASK-ID` is a task's.
- `needs your project`, too: a `uv init` that ran in the project's copy and finds a `pyproject.toml` there already,
  unless the README has its reader clone the project and go there, or runs it twice. The project's own `demo init`
  should cope with it. Nor is it a `go get x/demo` for a program: the README then runs `demo` below it, imports no such package,
  calls it no library there, and has no other way to get the program (`brew install demo`, a clone, a release). Go refuses that since 1.17, in any folder without a module, so it is a clear failure.
- What Go says to everybody about a program that `go install x/demo@latest` names: its `go.mod` has `replace` or
  `exclude` lines, its module has no such package, or has another name by now. Only if the message is about that path, nothing
  stands behind a `||`, and, in a local folder, it isn't the project's own program: that may only not be released yet.
- `other OS`, if the last thing that a command lacks is a module that only Windows has (`winreg`) and the README says
  that it only works there, or if pip has no `pywin32` and the README says so on a line that names it.
- `another Python version`: `python3.10 -m venv x` says itself what it needs. If the Python that the README asks for
  can't be installed, a note says so, and what may come from that isn't blamed: not a missing tool or a dead link.
- `no network`: the address of a well-known host (PyPI, npm's registry, GitHub, Ubuntu's archive, ...) wasn't
  found, or that host answered with a server error (5xx), refused the connection, never answered or had a
  certificate that isn't trusted, also with `--strict`. Not a 404 or, mostly, a 403: those are about the address. It must be the host that the error itself names, and nothing else may have gone wrong
  after it: a warning about an update check isn't why a command failed. Any other address may be mistyped in the README, so that stays a failure.
  But nobody wrote the address in the README that a package's own build downloads from, so if that gets a 5xx, a timeout
  or a broken connection, it may be any host's, as long as pip or uv then says that the build failed.
  pip and apt only say that there is no such package when their server is down or turns the machine away
  (`apt update` even exits 0), so unrot then asks PyPI or Ubuntu's servers itself, from the container, for 15 seconds at most, which
  the README's time doesn't pay for. If PyPI does have the package, for the Python that pip is for, the failure is
  unclear. It doesn't ask if something else failed after that. Known gap: of another index it says nothing.
  A download that isn't there (404) may hang on another answer: `v=$(curl -s https://api.github.com/.../latest | grep tag_name)`
  leaves `v` empty when GitHub turns the machine away, as it does after 60 questions in an hour. So unrot asks that address
  again, up to three of them, and if it gets a 403, 407, 429, 5xx or nothing, the step is `no network`. A 404 there is the README's.
- An option or a word that a program refuses, if it isn't in the README but came out of a `$(...)`: what a command
  prints there may be another thing in a terminal.
- `no build for this machine`: PyPI has the package only for another processor or system, or a program is for
  another processor (`Exec format error`): right for some readers, and no mistake that this machine could show.
  unrot's container has the processor of the machine that it runs on, so on a new Mac it is arm64. What a program is
  for, its file tells (`ShellSession.processor_of`), also if `sudo` gave it to `sh`. Docker Desktop starts x86_64
  programs with Rosetta, whose own error says enough (`processor.py`). The same goes for a `.deb`, a package that apt
  finds only for others (`[arch=amd64]`), and a wheel. A 404 for an address that is put together from `uname -m`
  counts if the machine is arm64 and the same address is there for x86_64: without that, the link is dead. What a
  script says itself ("Unsupported architecture: x86_64") doesn't count, as it may be the script's mistake. `uname -m`
  never says `amd64`, so if the address has it as it is, only a file with `x86_64` in its name counts. A later
  step that needs the same program names the first one that did: "as in line 102".
- `installed further down`: the project's own command, in a README that shows what
  it does before `## Installation`. So is `python main.py` that misses a module, if
  the project is only set up below it (`uv sync`, `pip install -r ...`). For any
  other tool, too late is a `fail`. If it
  was the block's first command, an install that fails later doesn't "depend" on it.
  If a later step that was to install the command couldn't be verified, `detail` names it and why:
  "installed further down: demo, by line 112, which needs systemd". That may also be `make install`,
  `./install.sh` or `apt install ./demo.deb`, if a file's name or a build file of the repo says that the command is
  the project's (`published.built_here`). That is no proof, so it changes the words, but no verdict. If nothing went
  wrong there, or the run never came to it, `detail` only says "uses a tool that the README installs only further down",
  unless that is for another system.
  At the end, a block whose tool is there by then runs again, whatever installed it: all of it, or from
  the failed line on if what is above that worked. So does one that missed a module, if a step for users below it
  that sets up the project worked. How that goes is the block's result, with a note that the README shows it before the install. A
  failure may come from the steps in between, or from the folder, so it is an `unclear error` whatever it says, also with
  `--strict`. The first try counts if the second makes another block fail, if it turns what needs something of
  the reader's into an unclear error, or if the module still isn't there.
- `secret`, also when a service answers 401 and the README tells of a key
  ("No API key needed" doesn't). Not for a server on the reader's own computer, and not for 403.

`apt install x` or `dpkg -i x` without `sudo`, which says itself that it needs root, runs again with it
(`retry._with_sudo`), and a note names the line if it then worked: a reader has `sudo` or is root.

`port taken` is a command that couldn't listen on a port, after an earlier block
of the README started a server that still runs. A reader stops the first one,
or starts only one of the two. If unrot can tell which server has the port, it
stops that one and runs the command again; otherwise the step couldn't be verified.

If the README above the command does install the tool, and it still isn't there,
it stays a `fail`. A README that wrongly says it works without Docker is
excused too: the study's review looks at these.

**Clear and unclear failures** (`evidence.py`). Many failures are unrot's
mistake, not the README's, and what tells them apart best is the error itself. So
each `fail` says whether its error shows what's wrong with the README:

- `clear`: a package or version that doesn't exist or doesn't fit, an extra
  that doesn't exist, a build that fails, `uv pip install` without a virtual
  environment if unrot couldn't make one (3.3), an import that fails right after its install, versions that
  clash, a file that isn't in the repo's folder but in another one, code too
  old for this Python, a missing system library, a requirement that pip can't read, a dead link, a download
  address that has moved, a GitHub repository that a stranger can't clone, because it's gone
  or private (GitHub asks for a login, does so again, and serves a public one in between), an option the tool doesn't have (in Go's words only for the project's own program, as `docker` lacks some of its options here), a command that the installed package calls
  something else (`my_demo` for `my-demo`), spells another way (`demo-live-stream` for `demo-livestream`, `video-demos` for `videos-demos`; neither if
  the README gets or links that name as a package of its own, `pip install demo-mcp` in a sentence, which a mere `_` for a `-` isn't) or doesn't have (it is installed, brings no command, and the README shows no other way to get one), a module of the
  project's own that its installed package doesn't have, or that is only installed as a tool of its own
  (`uv tool install demo`, then `python -m demo`), a `make` target that a clone made right above doesn't have,
  an argument that the command needs, shell completions written to a folder that nobody makes, a crash that is a mistake in the project's own code (a name that isn't
  defined, or an `AttributeError` or classes that don't fit together, that stop a module of the installed package while it is imported,
  also in a traceback that rich drew), `python -m x-venv` before `source x-venv/bin/activate`, more words than the
  program takes, a command that a missing backslash cuts in two, or with a long dash (`–name`) that the error quotes
  (not one in quotes, as in `demo ask "why —explain it"`), a note after `//` that npm takes for one more
  package, a build that needs OpenSSL's old hashes, so a Node.js before 17, in a README that
  names no version of it, a lockfile that is out
  of date. Also a program of the project's that stops and asks for a package (`X is not installed: pip install x`) which the README
  never names (not if it speaks of settings, optional dependencies or extras: there may be another way); a script that imports the folder it is in, where Python doesn't look
  (not with `PYTHONPATH` or an editable install); a script or a list of requirements that the project, cloned by the README, doesn't have
  (`advice.lacks_what_it_runs`: in a folder that it has, or its `setup.py`; not with another branch, for a name such as `my_script.py`, for what its `.gitignore` is about, or if a line that names
  the file speaks of making or getting it); a project that uv wants beside this one, and that the README doesn't get; a number or a date in the command that the program
  can't read; an argument that another package doesn't take any more; an `ssh://host:name` address; and a program that doesn't end but did nothing except crash, as a server that reloads its code does. Not where the README's "Requirements" list
  macOS or Windows and it never names Linux, or only to say that it is not tested or supported there ("| Linux | Not supported |"), nor for a
  command whose own comment says that it doesn't work ("# currently uninstallable"), nor where it says "This package can only be installed on z/OS" (or "Requires Windows",
  if that isn't about one feature), nor a build in "the virtual environment of your Demo Server" or below "Activate your Demo Suite virtualenv first", nor a `flask` command that isn't
  there, if Flask found no app: an extension adds such a command to the reader's own one (but that is a failure if the README has the
  reader clone the app itself and not install it), nor a missing module whose extra a comment at the command
  names ("needs the [plot] extra"), nor one that an extra of the project's own may bring, if no command installed
  that and the README speaks of it beside the command ("The web UI needs `demo[web]`") or with the command's subcommand (`| web | The UI |`, and
  `demo web`), or names the module's package ("FastAPI"), or the command names the extra (`--model openai`). Other words that
  both have (`uv`, `https`) say nothing. Any other extra that wasn't installed only makes the failure a "probably
  broken" one: most READMEs name some, and few have to do with the module. Nor is a module in the repo's own code clear if a sentence
  has the reader set the repo up (`pip install -r requirements.txt`, but not `docs/requirements.txt`), which unrot doesn't do from prose, and no
  command did, nor a crash while the program handles that a file from the command isn't there,
  nor a module that the README installs with apt (`python3-bs4`), also as a part of another package, for Ubuntu's own Python, which isn't the image's
  (`couldn't-verify`, also with `--strict`, but not in a virtual environment, where a reader lacks it too),
  nor a package from apt under "Ubuntu 26.04", or if the text right above has the reader add another source for apt ("Add our PPA", but not "Setting up the repository") and no
  command did, nor one that isn't published yet ("isn't on PyPI yet", "after the first release", but not "isn't on conda-forge yet"), nor one that the
  README has the reader make themselves, or that is only called `myplugin`. Not a build that stops for want of a
  program or a library that the README's text says is needed (not "You don't need Rust"), also if the build has words of its own for it
  ("pg_config executable not found", `Dependency "cairo" not found`). Not under a heading for contributors, unless the
  command installs the published package itself, or it is an npm script that `package.json` doesn't have: that is
  said for a contributor's step, too, though that only fails with `--strict`. A missing npm script or `python -m`
  module isn't clear if the text above the block names a folder that no `cd` enters. "In `web`:" or a heading "Web" is
  enough if the repo has a project there with that npm script, or that extra or group for uv.
  A package that npm or pip doesn't find isn't clear if the README shows a setting with another index that no command
  made (`@demo:registry=https://npm.pkg.github.com` for `@demo/x`, pip.conf's `index-url`), nor an option that pip doesn't
  have if the README names a pip version newer than Ubuntu's (24.0). A file on GitHub that pip doesn't find is a dead
  link only if GitHub surely shows its repository to a stranger (`ShellSession.shows`). Nor is it one if an
  index gave pip the link, or if GitLab's API (`/api/v4/`) says it, which hides a private project like that.
- `unclear`: everything else, such as a timeout, an exit code without a known
  error, shown output that doesn't come, or a missing file.

Decided (Dec 25): an unclear failure is `couldn't-verify: unclear error`, with what
happened in parentheses (a timeout and a missing tool speak for themselves, so there only the `reason`
in the JSON says it), and the run goes on after it as after any other
`couldn't-verify`. Most of them are unrot's mistake, and blaming a README wrongly is
worse than missing a failure. With `--strict`, for a maintainer's own README, it stays a `fail`. The GitHub
Action used `--strict` too until Dec 28. A test on well-kept projects then showed that most of its red checks were
for nothing that an owner would act on, and a check that is red for no good reason gets removed. So in the action an
unclear failure is now a warning on its line, and `strict: true` makes it a failure again. The price: most of the real
problems that `--strict` found in that test are warnings too, and don't fail the job. Wherever this section says `fail`, that is
with `--strict`, or if the error is clear.

**Broken and probably broken** (both `fail` in the JSON, with `sure` true or false; decided Dec 26). A clear
failure can still be unrot's mistake, and some kinds of error are far more often than others. So a README
is "broken" only if a step fails with an error of a kind that proved right again and again when
READMEs were judged one by one (`Kind.sure`): a package that pip doesn't find, an option or command that doesn't exist, a dead link, a repository
that is gone, versions that conflict, and an import that fails inside an installed package. With any
other failure (a package that doesn't build, code of the project's own folder that doesn't import, a wrong
folder, and with `--strict` an unclear one) it is "probably broken, please check". Both exit with 1, and the
block's own status is `fail` for both, with a `sure` of its own. A kind moves up only when new READMEs, judged after the rule was written, show that it is
rarely wrong.

Each kind names what an earlier step could have done about it (made a
folder, installed something, set a variable). Only a step like that makes
"may depend" of a clear failure. What `apt`, `brew` or `cargo` would have installed is nothing that Python
imports, and `uvx` runs a program apart from the rest. An option that the project's own program doesn't have is not
excused by anything but another version of it, an argument that it asks for not by itself (`demo init`), and a command that it doesn't have not by a system package.
`demo update task 3` is about the reader's data, and no update of `demo`. Its own
programs are also those that the repo's files name (`x-run`, of the package `demo`); an error that only this says it can't
be excused is no more than "probably broken". One that can't even be imported when it starts isn't excused by a step
with the same program (`demo setup`), nor two packages that don't fit together by settings that unrot wrote. A package that isn't found is excused only by what changes where
packages come from (an index, an apt repo, a script that may add one, logging in to a service), not by `python setup.py install`
(unless pip looks in a folder: `--find-links dist`). Once the project's own package is installed, another way to
install it that didn't run (`git clone`, `pip install -e .`, an update, a virtual
environment for it) doesn't excuse an error of its program either, unless that way asks for another version,
branch, Python or extra (one such as `dev`, in a section for contributors, counts only if the failing command names it, as in `demo docs`), gets it
from GitHub or under another name, or repeats an install from the source after other steps. The kinds were tuned on
the study's READMEs, with labels made by Claude that no person checked.

A README that says which Python versions it supports, without the image's
one, is `couldn't-verify: another Python version` when a package or a build
fails for that. "In an existing Python 3.8 environment" is for that one only.

Separately from the verdict, a README whose install step only appears in
prose gets a **"not copy-pasteable"** note (see 3.2).

So does a `pass` that only installs things (`usage.py`): **"only the install was
tested"**, as no command does more with it than `--version` or `--help`, or none that unrot could check, if there are
others. If the README
installed the repo's own Python package, unrot then imports it, with the README's Python and from an empty folder, and the note says whether that
works: some packages install, but crash on import. That alone never changes the verdict (below: if an example imports it). A package
that can't be found, takes more than two minutes, or needs a GPU, a screen or a Django project's settings, isn't mentioned.

**A broken way beside one that works** (`report._broken_ways`; decided Dec 28). A README isn't a `pass`, but
`couldn't-verify`, if what ran works, but another way for users to install, left out as `alternative to line N`, can't work.
Its steps keep their status, a note names the line and why, and nothing is a failure: the reader has a way that works.
Only three signs count: an address with `git://github.com`, which GitHub closed in 2022; `pip install .` below a `git clone`
that nothing enters, unless the text above, a comment or the prompt (`~/demo$`) shows the reader the folder; and the same install, after the
same `cd`, that failed in another step, for contributors say (`-e` or not, but with the same extras), if no package of
that name is anywhere for any Python. Any other error may be for what that step lacked, or for its branch, so
nothing after a `git checkout` counts either.
A file that the way needs and the repo doesn't have is no sign: a source package lacks some that the clone has.

**A package that isn't there, whatever ran before** (`registry.py`). Whether PyPI or npm has a package of a literal name
doesn't depend on any step. So after the run, if nothing failed, unrot asks them, from the container, for the names in the install
commands for users that didn't run to their end: not reached, held back, undone by an earlier step, left out for another
way, or as code in a sentence or a table. Only names go out, 40 at most, 8 at a time, 20 seconds in all; most READMEs need
none. Only a 404, given twice by a registry that does have a well-known package, counts: a dead network, a proxy or a limit
says nothing. In a block it is a `fail` (`no such package`), and what excuses pip's own error excuses this one, too ("not on
PyPI yet"). Another way, or a command in a sentence, only gets a note, as above. Not asked: a file, an address, a blank or a
sample name (`my-plugin`), a command, a README, a repo or a container with another index, what the repo has a project for (it may
not be out yet), the steps for contributors and other systems, one that the text calls private, planned, old, wrong or the reader's own, a line of the output shown below a prompt, one that the README shows to fail,
in a sentence what isn't called like the project, and `npx x` without a scope unless it is and no npm may have put an `x` there.
The same goes for what uv never takes (`never works`): `uv add x --extra a,b`, `uv pip install . --extra a`, `uv install`.
An extra that the newest release lacks, as far as PyPI knows its extras, in a command that didn't run, is only a note. So is one next to others that are there, in one
that did: pip installs those (but a `fail` with `--strict`).

**A program or an import that no step tried** (`usage.start_command`, `cant_start`, `cli._try_starts`). If all that ran works, unrot loads two things of the
project's own package: a command that the README has its reader run and that no step ran, and the modules that its Python examples import, but not in a `try` or a function.
The README has it run with a line of a shell block that starts with it (or with `uv run`), or with the value of `command` in an app's JSON or TOML settings; a package
name in a list of dependencies or behind `docker run` is no call, nor is `cd demo` or `claude mcp add demo`. As code in a sentence it is one, too, but then only a note can come of it. A command's
module is imported and its function looked up, as its script in `bin` does; the imports that the function
starts with are done too, as many do `from .server import run` only there, but it isn't called. At most five programs, and 60 seconds. It is the last question about the package, as one that hangs
takes the shell with it, and what only contributors are shown isn't asked about.

What `uvx` or `pipx run` starts, itself or in an app's settings, is always loaded in an environment of its own with nothing else in it, made with
`venv` and pip and removed afterwards (90 seconds for the install), as no other step matters to it: so it is tried even if another step went wrong. One such program is enough, and only one that
takes any version of the project's own package: not `demo@1.2`, `git+...` or `--with x`. A block about another version
(`Migrating from 1.x`) doesn't count, nor an environment that hasn't the newest release on PyPI: that one may be for another Python or system.
Settings for an app of the reader's (an MCP server) are also started (`apps.py`), two commands at most, each in an environment of its own, with the app's first question on stdin, up to the
first answer: what goes wrong later, or in handling a missing key, isn't the README's. Not if they are for a clone (`cwd`, `PYTHONPATH`) or another index (`UV_...`).

The README's line is then a failure (`can't start`), a "probably broken" one, as it was never run, but can't work for anyone. Most are packages that need another one without an upper limit, whose next major
version broke them. Only two things count, and wherever the README may know better, unrot says nothing:

- An installed package of someone else's doesn't have the module, name or attribute. Not if the README pins that package or gives it an upper limit (`x<2`, `x 1.x`), or names the missing module, nor for a name that only Windows or macOS has (`win_service_iter`).
- A module isn't there at all. Not if the README names it, its package (`yaml` is PyYAML) or its first part (LangChain, for `langchain_core`), or speaks of more to install (an extra, `.[viz]`, `--with viz`, `requirements-viz.txt`, optional dependencies that it doesn't list), unless that is for contributors (`.[dev]`); not a part of the project's own package, which
  a step may have to write (but in an environment of its own no step does); not what Python itself lacks in some version (`cgi`) or on some system (`winreg`), or what only a host program or a system package brings (`rospy`, `bpy`); not a settings module, which
  the reader is to write; not if the package needs other things on another system (`sys_platform` in its metadata).

Nor if it loads in the `.venv` that uv made, if the package is in there, too (`uv add demo x`).
Nor if pip took an older release for this Python. In the recorded runs of 3,963 READMEs, 13 imported their own package in an example, passed the conditions of then and couldn't be imported: read by hand,
all 13 were broken for everyone. Without such an example it was 8 of 11 (the rest: a Keras without its backend, twice, and a beta that a second install replaces), so there it stays a note.
Two doubts are left. A step that installs something and didn't work, or wasn't run (but not one for another system, or another way), may have had to bring what is missing: then the README is `couldn't-verify`, with a note for a
program. And a step for contributors may have put a clone, or other versions, in the release's place: then the release that the README installs is tried once more in an environment of its own, and has to
fail in the same way. If the README installs none for its users, nothing is said.
A program that the README installs and never has anyone run is loaded too, but if it can't start, that is a note and no more.
A held-back step whose program isn't there at all is `couldn't-verify: assumes a tool` (`report.without_tools`), only for a file of the reader's: with
a blank, too many such lines aren't commands.

**A line that its own program doesn't take** (`refused.py`, `cli._ask_parsers`). A step that needs a key, a file of the reader's or a GPU isn't run, nor is what stands below it in its block, and
a step that went wrong may do so for an earlier one. But if the project's installed program has no such subcommand or option, the line can't work for anyone. So if nothing failed, unrot asks the parsers of these
programs about such lines, those for contributors aside: at most 200 lines, 10 seconds each. The program isn't asked for its help, whose words say little. `parsers.py`, run by the Python that the program's script in `bin` names, starts
it as that script does, up to where it hands the line's words to argparse, click or Typer, and is stopped there. From there on only the parser that it has built is asked, and without its types, defaults and required options, which are about values.
A program that gets to know what its parser refuses (`standalone_mode=False`, `exit_on_error=False`, an `error()` that doesn't exit) isn't blamed for an unknown subcommand: it may take `demo hello` for a question.
`python -m demo.server` is asked in the same way, if `demo` is the project's own installed package: whether it has that module, and then its parser. Not if the project's folder has that module, or the README another thing of its name (`demo-server`, `server.py`), nor in a block that goes to another folder or sets `PYTHONPATH`.
A program without one of the three isn't asked, nor one that uses another such library too, nor one that goes online, starts another program or writes a file before that (it may do anything else, in the container, as the last thing there), changes the words first, or finds its commands in a way of its own (a click group with a `get_command`).

Such a line is a `fail` (`no such option or command`), a "probably broken" one. Not if the word may be a blank or the line is syntax (`[--x]`, `a|b`, `COMMAND`); if a step was to install something else than the project and didn't, a plugin
say; if the line sets a variable (`DEMO_BETA=1 demo x`); if the text right above speaks of a plugin or a new version; for a subcommand, if the program's source adds one of that name that isn't there now (it may need another package or system), if the README names an extra that no step which worked installed, or has the word as a key, a table, a value or in quotes, as settings do, as a function or a file; nor if the text says that it is about another version,
or a mistake on purpose. A value that isn't among an option's choices, or an argument too many, says nothing: too often a file, a model or a server decides that.

The same counts for a program that unrot starts as an AI app would: if it ends at once and says that it knows no such option or command, and the app's settings in the README give it that one, the line is a `fail`. One that lacks a required option isn't, as a variable may stand in for it.

If the first line of a step that waits for the reader (`build-index --out YOUR_FOLDER`) starts a program that isn't there after the README's installs,
and that the README says nothing else about, that is a note ("there is no command `build-index` after the README's installs, only `demo`"): whoever fills the
blank in needs the program, too. None if the project's package didn't get installed, or a step was to install something else and didn't.

The same question about the commands that a sentence or a table names (`` `demo pull x` ``) only gives a note, as code in a sentence can be
about anything. There is none if the text, its headings or what stands above its list or table speaks of a version, a plan, a plugin or what is gone or wrong, or if a step was to install something else and didn't.

**What the Python examples use** (`examples.py`). unrot runs only shell commands, so a README can pass whose Python
example fails on its first line: `from demo import x`, where the released `demo` has no `x`. Whatever the verdict, if
the package got installed, unrot compares its Python blocks, untagged ones and Python tagged as shell too, with the source of the
project's own installed package, in the README's Python or else in the `.venv` of the folder, or of the one that unrot makes for `uv add`. Nothing is imported or run: a script reads both as syntax trees, with the README's Python
(3.9 or newer) in isolated mode. After 20 seconds it tells what it has found by then, and it reads only regular files of the package, no links, up to 1 MB each. Each thing that can't work
gets a note, at most three, and never changes the verdict: "line 14: `run()` of demo 1.2 takes no `speed`". There are six: an import, or an
attribute of a module, a class or an object, that isn't there; an argument by name that a function doesn't take; one that it
needs; too many; a use that can't work (an object without `__enter__` in a `with`, one that takes no `[...]`, a module that is called, a missing `await`; not an object that is called, as `handle(x)` may be a function of the reader's);
and a class or function of the package that the example uses and never imports, though it imports others of it (not with a star import, nor if an import above has the name). An object is known if the examples or the package make it by calling its class (`self.jobs = Jobs()`, but not `jobs = Jobs()` in the
class itself, as in an ORM), or if an annotation names that class: what a function returns, an attribute, what is set on `self`.
Not if another class of the package inherits from it, also under another name, as the object may be one of those. Python's own plain `@dataclass` takes its fields; Pydantic's, for one, may take others. What a class gets from Python's own classes, `pydantic.BaseModel` or `msgspec.Struct` is known, too.
A module of someone else's that nothing seems to install isn't told: a step that didn't run, an extra or another package may bring it.
It must be right, so unrot says nothing about what the source doesn't tell for sure: a name bound in an `if` or a `try`, or to two things in the
examples; what has another decorator (but not `@contextmanager`, `@cache`, `@abstractmethod`, `@final` or `@override`), a metaclass or a `__new__`, or a class whose base is from another package (but those just named); a name that code elsewhere in the package sets; `__getattr__`, `setattr`, `globals()`, `exec`, `extend_path`;
a compiled module, or one with a `.pyi` beside it; a call shortened with `...` or a comment; a lambda or a comprehension. Nor about a block for contributors (one under "Quickstart" or "Getting started" is for users, also if it says "for Python developers"), an indented one without an import, which may be output, or one that shows an error, or whose
heading, sentence above or comments speak of a later version, an old one, a migration, a plan or what doesn't work; what the README has the code of,
or a name like `MyTool`, `mytool` or `some_function`, which the reader writes; a module that an extra or another package in the README may
bring; an older release than the newest on PyPI, if the README installs both; or a package whose `requires-python` isn't for this Python, as pip then takes an older release.
Two more notes come from the text of the examples alone, each at most once: the first line, and how many more there are.
One is for a block tagged as Python that isn't valid Python. It needs a line that looks like code and one of a few of Python's messages, such
as a bracket that is never closed, a comma missing at a line's end or an unexpected indent; a bare "invalid syntax" counts only on an import, as it is
mostly a signature, a sketch, output or a newer Python's syntax. With any other line, it is a slip if a few small repairs of one kind (`_mend`: a comma,
a colon, a value for `"a": ,`, a date that isn't in quotes) make the whole block valid, also in a line with an f-string. Nothing is said about a prompt (`>>>`, `In [1]:`), a diff, an example of what is wrong, code cut out
of an indented place, a line with an f-string (its rules changed in Python 3.12), or a blank to fill in (`...`, `<name>`, `{{ }}`) on those lines or beside them.
The other is for a name that nothing gives: `true`, `false` or `null`, or a well-known module (`np.`, `os.`) that nothing above imports, in an example
or in words; a star import may give any; or a slip for another name of the example (`usage._meant`): one that is spelled almost like what it imports, or almost like, or with a word of, a value that it
gives and never uses (`info = ...`, `print(info_text)`), but not `api_key` or `user_id`, which the reader fills in. It needs a block with imports of its own, without `...` or any other unknown name; else that is a piece of something,
as is what goes into a file such as `settings.py`. Blocks with a line of over 2,000 characters are left out, as Python itself can take long for them.

Decided (Dec 25): a block that exits 0 but shows that one of its commands failed (`evidence.bad_line`)
is `couldn't-verify: printed an error`, also with `--strict`, as the cause isn't always the README (but see below for extras). Bash only reports the last command of a pipe or a
line, and some tools just warn. The list is short and literal: an extra of the block's own install that
doesn't exist, output that ends in a Python traceback (also if the message has more lines right below, as pydantic's does: its first line says so, and the last
one is indented), `cat` or `find` on a missing
file that the block names, git's `fatal:` after a `git clone`, a nox session skipped for want of
its Python, curl's HTTP errors (and what Express, FastAPI and Go say of a route that isn't there, unless the README shows that, or says "404" or "not found" right above or in the block), pnpm finding no project for a `--filter`, and curl or wget finding nobody at an
address that the block names (not on this machine, where a server may need more time, nor with `--retry` or in a loop
that tries again). A command that expects to fail
(`cat x || touch x`) doesn't count, and what fails later isn't excused by it.
One of these is a failure, a "probably broken" one, also with `--strict`: an extra that no reader gets
(without `--strict`, not one next to others that are there, see above).
That is so if the newest release on PyPI doesn't have it either: unrot asks PyPI from the container
(`ShellSession.lacks_extra`), as pip may have taken an older release for its Python. And if the block installs the
project's own copy (`.[gui]`, a path, a wheel, `demo[gui] @ git+...`): there the installed package's metadata tell
(`ShellSession.extras_of`), if it has the project's name or its folder is one of the repo's, not one that the README
made. Then unrot must stand in the right folder: not if the text above names another one, a `cd` before it didn't run,
another project file in the repo has that extra, or the text or heading above names such a project's folder ("In `server`, run:").
Nor if the README knows: it shows the installer's warning below the command, says beside it that this comes
with the next release, or calls the name a sample ("Replace `gui` with ...").
These questions run in the README's shell under `timeout`, as a `python` that hangs would keep the next step from running.
It isn't a failure if the package always installs what the extra is named after, or if the name is `all`; a sample
(`demo[extra]`, `demo[X]`) isn't even an error. Names are compared as pip does (`Dev_Tools` is `dev-tools`), of several extras the
first that is really missing counts, and an extra that a dependency asks for never does (pip names who wants
it, and uv shows a version, not an address). pipx doesn't show the warning, so there unrot looks at what it
installed. For contributors, all this counts only with `--strict`. `uv sync --extra gui` fails by itself. It isn't `sure`: no local
copy with a missing extra has been judged yet as a step for users, and some judges call it "only a warning".
If a tool such as `pytest` is then missing, the detail names the extra, not only the tool.
Decided (Dec 27): nor is a block a pass whose output ends with an error ("Error: API key not found.",
`evidence.last_error`), unless the README shows it near that step, or with a question that nobody answered
(`needs.open_question`: "Proceed? [Y/n]", a menu). The first is `secret`, `needs your file` or else `printed an
error`, the second `prompt`, unless its input is piped or redirected (`yes | demo`). A later failure may
depend on that step, but not on one that only `printed an error`.

Skipped blocks (`not shell`, `other OS`, `illustrative`) are listed in `plan`
but don't get a verdict. A README's verdict is `fail` if any block fails,
otherwise `couldn't-verify` if any block couldn't be verified, otherwise
`pass`. Steps for contributors (under "Development" or "Running tests", below a line
like "For development:" or "To run tests:", a block that only runs the project's tests or
checks or builds its documentation, one that installs `requirements-dev.txt` and does nothing for users in a section that isn't about installing or using it, or one with a command that publishes a release: the heading "Releases" alone isn't enough,
but "Making a release", "Regenerating the client" or "For maintainers" is, as is "Building documentation" for a block of the project's own tasks, unless the block runs the project's own command; one that only installs the released project by its name is always for users)
that couldn't be verified don't count if a step for users passed that installs or
uses something, and all of those steps ran: the README can still pass, with a note
that names those lines. One that fails still counts, and so does one that runs the
project's own command, or stopped at a module of its own (`python -m demo`), unless a step for users that passed
runs that command, too: `demo run` under "Running tests" may be what the project is
for. So does a start command (`npm start`, `npm run dev`) that `package.json` doesn't have, if the repo publishes no
package and the README shows its users no other way to start it: "Development" is then how everyone runs that app.
A block for users that stopped where only the project's own tests, linters or build were left (`pip install -e .`,
then `pytest`) is set aside like them (`installs.leaves_its_work`; what may set the project up, as `make sync`, `make check` or a script in its `tests/`, only
below an install from its folder), unless the README has its reader check the install
with them ("Verify:", "Quickstart"), speaks of "your" tests, or is about a tool for that.
The same goes for a step that only sets a value of the reader's own (`export API_KEY=your-key`,
also after an install in the same block): there is nothing to check, and a command that needs the key is a
step that couldn't be verified itself. The terminal summary ends with `README:` and the verdict in words if any block has one.
For another file it has that file's path in place of `README`, and unrot's own sentences and notes have its name.

A step below "If you get an error that ..., try:" doesn't fail the README, unless it runs the project's own
command: most readers don't get there. Nor does an install that finds nothing below a text that says it is "not on public PyPI".

A step that fails after one that only the reader can do is still theirs, for the same reason ("needs Docker, as
line 12 does"), if its error says so itself (`needs.waits_for`): it names the command that wasn't run ("Run `demo
init` first"), a file that the command writes (`-o rules.csv`) or a name that it gives (`demo add night`), or nothing
answers on a port of this machine where the command starts a server, and no other server of the README runs, nor
did the failed block start one or print another traceback: that is a crash. Not if both only read the same missing
file: that may be the README's mistake.
The same goes for an error that ends with the program's own settings, session or index not being there ("No saved
connection", "demo is not set up": `needs.not_set_up`), if the undone step has the command that makes it (`demo init`
for settings, `demo index` for an index, but not `demo login`), the error tells to run no other command, the failed
command doesn't name what is missing, and nothing else above went undone. And for one that ends with "DEMO_URL is not
set", if the undone step exports it and no other command speaks of it (`needs.unset_setting`). That the README names
the variable isn't enough: it may call it optional, or leave out how to set it. A table that lists it as one to set is
(`needs.named_setting`), but not with a default there. And a refused connection to the usual port of a server that the
README names (6379, Redis) needs another product (`needs.absent_server`), unless a command may be there to start it
(`make services`, `demo up`).

A release file that the text above has the reader download (`chmod +x demo-linux-x64`) `needs your file`, unless a
command gets a release: then one of the names may be wrong. If the README never has its reader get the repo, so do JSON,
XML and SQL files that an installed tool is to import, but not to run, and `data/x.csv`. An error that quotes `/path/to/x`, `0xYourAddress` or `demo==X.Y.Z` is a `placeholder`.

A README that calls `python3.11` gets it, beside the image's own Python (`supply.py`): the command says itself
which version the reader needs, so nothing is to blame.

**A pass that tried nothing.** If all that ran is `git clone`, `cd`, `export` and the like, a note says that the project itself
wasn't tried (`report.only_prepared`). It stays a `pass`, as those commands do work.

**Works as far as unrot can check** (`works-so-far` in the JSON; decided Dec 26). When a step
for users that installs or uses something passed (or, in a block that stops at what only the reader has, a command
above that did), all of those steps were tried, and
the only ones that couldn't be verified lack what nobody but the reader has (a key or an account,
a value to fill in, a file of their own, Docker, a GPU, a display, another product, an answer
to a question, an SSH key, systemd) or only end when the reader ends them, more tries wouldn't tell more. The same goes for a block that builds the
project from source ("Build from source", "From a checkout:") where the published package was installed, unless it
installs another project or fails: a reader who has the package doesn't need it. That is its own verdict, between `pass` and
`couldn't-verify`, with a note that lists those lines and what each of them needs. Any other
reason (an unclear error, a step that may depend on another) keeps the README at
`couldn't-verify`, and so does a key that the README never mentions: something there went wrong, and it may be the README's mistake. The detail names that key.
Its service's name in the text is enough of a mention, but not the project's own name (`DEMO_API_KEY` in Demo's README, which
then has to speak of a key, token, login or the like, and not set a key of the project by another name, `DEMO_TOKEN`), nor GitHub's in an address of a repository.

Decided: after the first failure, stop and mark later blocks `not reached`.
A real new user stops there too, and later blocks almost always depend on
earlier ones. One exception: a tool the README never installs. If unrot can install the tool (`supply.py`: uv, pipx, poetry, pnpm, corepack, jq, task and
the like), it does so outside the README's shell, runs the block again from the
command that failed (`retry.py`; `cd app &&` in front of it has worked), and goes on. What came before the `&&` counts as
done for later blocks, too: `demo make && open out.html` leaves only a file unopened. `gh`, `aws`, `az` and `gcloud` do
nothing without an account, so they are `another product`.
Not if commands after that one ran already, as they would run twice.
A program that the README built (`go build`, `cargo build`, `make`) and then calls by its bare name is not on the PATH either:
if it is where they leave it (`.`, `bin/`, `target/release/`, ...), seen from the shell's folder, one above it or
the repo's, and isn't a file of the repo, unrot links it and runs the block again, for the steps after it. The link
is in `~/.unrot/bin`, last on the PATH, out of the way of the README's own `sudo cp demo /usr/local/bin/`. A reader gets "command not found", so that
block itself is no pass: it couldn't be verified, unless it fails with the program too. For a tool that unrot
installed, what the block came to counts, and a note says that the README doesn't tell how to get the tool, unless it
does in some way:
it links to it (a badge alone tells nothing), lists it as needed (under a heading or a line "**Prerequisites**", also below the block, or in a
line such as "Requirements (Linux): Ubuntu 24.04, ffmpeg 6 or later"), says to "just install `uv`" or that it is
needed ("Requires uv 0.5 or later", "Make sure uv is installed"; not "We use uv", or "For the docs, ..."), or
it has an "existing conda environment" in mind. Until Dec 28, 2026 the block failed for it, except for uv and pipx. In the READMEs judged
one by one, that was wrong or debatable more often than right: readers know such tools, or have them. With
`--strict` it still fails for each that the README says nothing about. A step for contributors is
about that step only: a later one that runs the tool is judged as if it weren't there. If a block lacks several tools,
its detail names them all. A step that wasn't run for want of a file of the reader's `assumes a tool`, too, if its command
isn't there at the end and the README never says how to get it: the file alone wouldn't do.

**Libraries of the system.** A build that fails for want of one (`openssl-sys` of Rust, cgo, an npm package that is compiled) says so in the words of
pkg-config, the linker or the compiler. If unrot knows the Ubuntu package (`libraries.py`), it installs that with apt, outside the README's time
budget, and runs the step again, at most four times in one README. For a desktop app (`wry` or `webkit2gtk` in its
`Cargo.lock`) it installs all of them at once, as each missing one costs a build. Not if the repo itself has or makes a library of that name. A note names the package, and whether the README's text speaks of it. What a Python tool
builds has its own rules (section 3), and so has C that is compiled by hand, and nothing is installed with `--strict` and for `unrot fix`. If the step still fails then, its first error counts, as
for the repairs above.

**The project's own program.** A README may only link to the page where its program can be downloaded, and then run it. If a step
lacks a program that the repo's own files name (or a folder `cmd/demo` of a Go module), the README says somewhere how to get it
(a link to the releases where it speaks of downloads, `brew install demo`), and no command could be what installs it or gets a release or the package, unrot gets it as its reader
would, outside the README's time budget (`release.py`): from npm, if the package there names this repo; else the file for
this processor in the latest GitHub release, by its name (`demo_1.2_linux_amd64.tar.gz`, not `demo-server_...`), and only if a program `demo` is in it; else it
builds a Go program from its own copy of the repo. It goes into `~/.unrot/bin`, and a note says what unrot took, and for which line. If the
README says nowhere how to get the program, that stays open. A step that fails after that is never the README's mistake, which may
be about a version that isn't out yet, or is built with more in it. With `--strict` and for `unrot fix`, nothing is got.

**conda.** For `conda` or `mamba` that is Miniforge, for `micromamba` its own program, both a fixed version
with its SHA-256. The rules above hold for them, too. Its packages come from conda-forge
(conda.anaconda.org). unrot doesn't use Anaconda's installer or its `defaults` channel by itself, as a company has to
look at their terms first; if the README or its `environment.yml` names `defaults`, `pytorch` or `nvidia`, conda gets
them from there, as the reader's would.

- The README's shell, and each new one, is like a new terminal after `conda init bash`: `conda activate`, `mamba
  activate` and `source activate` work, for this block and later ones. A script that calls `conda activate` itself
  fails, as it does for a reader. But conda's own environment (`base`) isn't active, as its Python would hide the
  image's; its programs come last on the `PATH`.
- Miniforge is in `~/.unrot`: a README may itself install it to `~/miniforge3`. `micromamba` is where its own installer
  puts it, in `~/.local/bin`, with its environments in `~/micromamba`: each has its own root folder, as for a reader.
- `conda install x` with no environment active would then install where `python` doesn't look. So unrot activates one
  first, without a name that a README could use, with the image's Python version, that also sees what pip installed so far.
- conda answers Y by itself (`always_yes`), as apt does. `Proceed ([y]/n)?` doesn't need that, nor the retry with Enter
  (3.3): conda and mamba take the end of their input for the default. But the default is no where an environment of that
  name is there already, as when a README shows two ways to make it.
- What compares the README with the machine's Python goes by the environment's while one is active (`python` in the
  result): a README for Python 3.9 to 3.11 with `conda create -n x python=3.10` has the right one. If it is the wrong
  one, and the README's own `conda create` asked for it, that is no excuse.
- `conda activate x` without any `conda create`, `conda env update` or `conda-lock install` in the README, above or
  below, `needs your conda environment`, which only the reader has.
  If the README does make one, but not under that name, the error is unclear: `x` may still be the reader's own ("in an
  environment that you already have").
- A module that the environment lacks, but the image's Python has (that very one, `x.y` and not only `x`, and not one of
  Python's own), isn't blamed on the README: the environment may be
  another way than the `pip install` above it. Nor the reverse: a program that pip installed before that environment
  runs with the image's Python, and lacks what `conda install` added. Neither is a package that conda doesn't find,
  unless with `--override-channels` in that command or as `channel::x`: Anaconda's own channel may have
  it, which a reader with Anaconda has beside those that the README names. Nor on ARM, for which there are fewer.
- The cost: about 10 seconds and 130 MB of download, which don't count as the README's time, and 700 MB of disk in the
  container. Then 15 to 30 seconds and 200 MB for each environment with Python, or minutes and gigabytes with PyTorch.
  Those do count. A README without conda pays nothing.

**The Python version.** If the README says that it isn't for the image's Python
("Requires Python 3.13 or newer", or a badge with "python 3.13") and the `requires-python` in its `pyproject.toml`
says the same, a reader gets that Python first. So does unrot, before the first
block: the nearest version that both allow. A note in the report says so.
If only the `requires-python` excludes the image's Python, unrot stays with that Python, as a reader would: the
README doesn't warn them. pip then takes an older release of the project's own package and says nothing.
The result is then about that one, so a note says so: "the README installed demo 1.0, not the newest, 2.0: that one
needs Python >=3.13, and with Python 3.12, as here, a reader gets the older one without a warning". It is never a
failure. unrot asks the README's own Python which release it has, and then PyPI, from the container, for the
newest one and its `requires-python`: the repo's own version may not be out yet. Without an answer there is no note. Nor is
there one if the README itself picks a version (`demo<2`) or installs from a file of requirements or constraints, or if
the package is in an environment that the shell has left, as with `pipx` and `uv tool`.

**The project's packages.** Decided (Dec 27), as for a tool that the README takes for granted: a script of a Node.js
project that fails because `npm install` never ran there isn't a dead end, but something the README leaves
out. unrot takes it for that if npm, yarn, pnpm or bun says that a command or a package isn't there (never bash itself about the block's own
command), the `package.json` around the shell lists packages, no `node_modules` is in its folder or at the top of its workspace, and no command above it
was to install them: one that failed, or ran in another folder, is the README's to answer for.
Then it installs them at the top of the workspace, outside the README's time budget and for 280 seconds
at most, with what `packageManager` names, else what has a lock file there, and runs the step again from the command
that failed. A note says so, and whether the README at least mentions an install. That is done once per folder. If the install fails, or
doesn't bring what was missing (`black` in a Makefile, next to a `package.json` for the docs), nothing runs again, there is no note,
and all is as it was before. The lock files and the `package.json` are put back in any case, so that an `npm ci` further down still
fails for a missing lock file (not for Yarn 2 and later, which runs nothing without one). That is done before the step goes on: what its own
commands write into them stays.
If the step sent something to the background above the command that failed, the error may be from that. For one server and a `curl` to it, with at most
`sleep` in between, unrot runs it again from the server's line on; else there is no repair, here as with Node.js.
yarn and pnpm come in the version that `packageManager` names, as they refuse to be another, and corepack isn't part of Node.js any more.

**The Node.js version.** If the README names a range that leaves the image's Node.js out ("Node.js 20.x – 22.x"; a lone "Node.js 18" is the
oldest that will do) and the `engines` in its `package.json` does, too, unrot gets that one before the first block, as for Python.
Else a step may fail in a way that a newer Node.js can cause: a package doesn't compile (`gyp ERR!`), a package manager or the project says that it
isn't for this version, or a package crashes with a `TypeError`, `ReferenceError` or `SyntaxError` of its own.
Then unrot tries at most two older ones that `engines`, the README, and the error itself allow: what `.nvmrc`, `.node-version`, `.tool-versions` or Volta's settings
name, then 24 and 22, and one that is out of support only if the project allows no other. They come from nodejs.org, checked against its
`SHASUMS256.txt`. `node_modules` is set aside if what runs again is an install into that very folder (not with `-g` or `--prefix`,
in a subshell or after a `cd`), and comes back if that puts nothing in its place. But if the folder was there before the step, or a command
above in the step may run Node.js, it may have something else in it (`npm run generate`), and there is no repair.
For other commands it is rebuilt if something in it was compiled. The first one is kept until the step works, and a rebuild that is cut off counts as no help.
A crash in a package may have another reason, so the command first runs once more with the same Node.js, and if it doesn't
crash again, the first result stays. Only if the step then works, or comes to a later command, does unrot go on
with the older version, and a note names both and what the README says of it. If not, Node.js and `node_modules` are put back, and the
result is the first one. A build that needs OpenSSL's old hashes stays the README's mistake
if that names no version of Node.js; if it does, the one before 17 that the project names is tried.

If a step still fails after one of these repairs and came no further, or has an error that would be the README's mistake where the first one
wasn't, the report has the first one, and a note says so: the repair may have caused the other (`mkdir` of a folder that the first run made, say).

Later steps run with the older Node.js, too, and may fail for what that lacks (`Temporal`, `--allow-net`). Unless the README asks for an older one,
that is never its mistake: a step that may run Node.js and fails, or prints something else than the README shows, is at most
`couldn't-verify: another Node.js version`. That is any step with npm and the like, `make`, `curl` or a program that unrot doesn't know, as it may be a script
of the project.

All that is matched against the README and a command's output has a limit on each run of characters: a stranger's text must not keep the machine busy.

With `--strict` and for `unrot fix`, which have the README say it, neither repair is done: no packages are installed, and no other Node.js is
tried after a failure. The one that the README itself asks for is installed before the first block there, too, and yarn and pnpm
come in the version that the project names. With `--image`, Node.js is always the image's own. A Node.js that the README
installs itself (nvm) is left alone. Known gaps: a command that goes to another folder by itself (`npm --prefix web run build`).

## 5. The "brand-new user" environment

Decided: one Docker image, `ghcr.io/artyomsimitian/unrot-base` (built
locally from the packaged Dockerfile if it can't be downloaded). Ubuntu 24.04 plus
git, curl, openssh-client, build-essential, iproute2, unzip, xz-utils,
Python 3.12, Node 26 LTS (npm, npx), Go 1.27 and Rust 1.100 (rustup, cargo,
minimal profile). About 2.8 GB, most of it the three toolchains. Also the
commands an ordinary Ubuntu 24.04 install has and the bare Docker image leaves
out (Dec 23): `add-apt-repository`, wget, gpg, lsb_release, file, rsync, less,
nano, vi, ps, killall, lsof, time, bc, zip, ping and nc. And the shared
libraries of an Ubuntu desktop that Python packages load without shipping them (libGL, libSM, libXext,
libglib, ...): `import cv2` fails without them, which only happens on a server or in
a container.

The base image digest, the exact Python, Node, Go, rustup and Rust versions,
and a SHA-256 for every download are pinned, so a study run later gets the same machine; apt
packages come from the 24.04 archive at build time. The tag carries a
hash of the Dockerfile, on ghcr and locally, so a changed Dockerfile means a new
image, and a published tag is never replaced (docs/releasing.md). An image
given with `--image` is pulled if missing but never built, and runs as its
own user in its own `$HOME`.

Decided details, because they change the study's numbers:

- **Python without the PEP 668 lock.** On Ubuntu 24.04 the system Python is
  marked "externally managed", so a plain `pip install foo` fails. Many
  READMEs say exactly that, and it works on most developers' machines (pyenv,
  conda, python.org installers, the official `python` Docker image). So the
  image puts a Python without the lock (a standalone CPython build) first
  on `PATH`, and `python` points to `python3`. The study's method section
  states this choice.
- **User.** A normal user with passwordless `sudo`, the way a new developer's
  laptop works, not root. sudo's `PATH` includes the image's Python, so
  `sudo pip install ...` and the tools it installs work.
- **apt answers Y.** Decided (Dec 21): the runner sets apt's `Assume-Yes`
  in every container, also with `--image`, since nobody is there to press Y
  and `sudo apt install x` without `-y` works for a reader. Decided (Dec 22):
  a package's own questions (tzdata's time zone) get their default answers,
  as with `DEBIAN_FRONTEND=noninteractive`, set in debconf's settings since
  `sudo` drops the variable. The cost: a README that a reader can't follow
  without answering a question passes without a word about it. It is worth it,
  as the reader is there to answer, and without it a menu fills the output, and a
  package that can't do without an answer fails for a reason that isn't the README's.
  Other prompts get Enter (section 3.3), and apt still refuses to remove
  essential packages.
- **git has a name to commit with.** A reader who uses git has told it who they are,
  so the container's system settings do too. What the README sets itself goes first.
- **`apt update` runs first if the README skips it.** Decided (Dec 21): the
  image has no package lists, so `apt install` alone would fail with `Unable
  to locate package`, while an Ubuntu desktop refreshes them by itself. When
  the first `apt install` that runs has no `apt update` before it (or
  `add-apt-repository` or a NodeSource script, which update too), unrot
  updates before the first block, outside the README's time budget, and the
  report's `notes` say so. An install behind `xargs`, `timeout`,
  `nice` or `sh -c` is seen, one inside a script file isn't. If the README
  has an `apt update` that isn't run here, the note says that instead. If the
  update fails, also for only one of the image's sources, unrot fails (exit
  2), not the README.
- **Toolchains where their installers put them.** Node in `/opt/node`, owned
  by the user like an nvm install, so `npm install -g` works without sudo.
  Go in `/usr/local/go` with `~/go/bin` on `PATH`, as go.dev's install
  steps say. rustup and cargo in `~/.rustup` and `~/.cargo`, as
  `sh.rustup.rs` installs them, with `~/.cargo/bin` on `PATH`. All are on
  `PATH` in a non-login shell (set in the image, not in `.profile`). Go is
  fetched as the module proxy's toolchain zip (what `GOTOOLCHAIN` downloads;
  the same files as the go.dev tarball), since `proxy.golang.org` is
  reachable from more networks than `dl.google.com`.
- **No extra tools such as `uv`, `pipx` or `poetry`.** Decided (Dec 21):
  adding tools the README tells users to install would hide genuine errors.
  (The image build uses uv to fetch the standalone Python, then deletes it
  with its cache.) READMEs that use one with no install step for it, in a
  code block or in prose (ruff, FastAPI), get a note that says so, and with
  `--strict` fail with "assumes a tool the README doesn't install". An install step that is only in prose is run (see 3.2).
- **Network** is on (installs need it). No credentials of any kind are in the
  image or the environment. The container has no route to 169.254.0.0/16, where a cloud
  machine hands out its credentials, nor to the IPv6 addresses for that of AWS and Google Cloud. A second
  container with only the right to change the network sets that before the first block. It is of unrot's own image
  if that is on the machine, else of the one from `--image`; none is fetched for it. unrot leaves the routes alone, with
  a note, if that image has no `ip`, the container shares the machine's network, or the DNS server is in that range:
  on Google Cloud it is that very address, so nothing is blocked there. It never fails a run.
  It is against ordinary packages: with `sudo`, a raw socket doesn't ask the routes.

## 6. Overrides and config

**The config file isn't built yet**: it waits until after the study (3.2).
The HTML comments work today.

Decided: `plan` shows every decision; overrides live in a small config file
keyed by a hash of the block's content, plus optional HTML comments for
blocks that change often.

```toml
# .unrot.toml
[blocks.3f9a1c2e]      # first 8 hex chars of sha256(normalized block text)
action = "skip"
reason = "needs a running Postgres"

[env]
DATABASE_URL = "postgres://localhost/test"
```

```markdown
<!-- unrot: skip "needs a running Postgres" -->
<!-- unrot: run -->
<!-- unrot: background -->
```

`run` runs a block that a rule would skip or mark `couldn't-verify`;
`background` does too, and starts its last command as a server. Neither
turns a block tagged as another language into shell.

`--skip-line N` (also with the line of the ```` ``` ````) and `--stop-line N` say the same from outside, for a README that
isn't ours to edit: skip the block with README line N, or end its script before
the command there (`couldn't-verify: noted by hand`). A line in no block is an
error. The study uses them for what its review found (section 7).

Tradeoff: the hash keeps the README clean but goes stale when the block is
edited; `plan` prints stale hashes as warnings. The HTML comment survives edits
but is visible in the raw README. Decided: file name `.unrot.toml` (TOML,
since `tomllib` is in the standard library since Python 3.11).

## 7. The study

Decided: the first 500 Python repos by stars that have commands to try; other languages in week 4
if time allows. Fix PRs only for failures reproduced by hand, at most one per
repo, written and opened by Artyom over a few weeks.

How it runs:

1. Select repos with the GitHub search API (`language:python`, sorted by
   stars), without archived repos and forks. The list is frozen, three times
   as long as needed: `study/candidates.json`, searched for on Dec 23, 2026
   with a GitHub login, as the machine's searches without one came back
   incomplete.
2. Go down the list with `unrot plan` until 500 READMEs have commands to try,
   and pin each to its commit of that moment. Passed over, and counted by
   reason: no README, not Markdown (`.rst`), no commands ("no install
   instructions" is a finding too), and the scanning and attack tools in
   `study/left_out.txt`, which would act on other people's machines. So these
   are the first 500 with something to run, not the top 500, and the write-up
   says so.
3. Run `unrot run --json` per repo with the default timeouts (10 min per
   block, 30 min per README), and keep the README, the plan with its scripts,
   the raw JSON and stderr.
4. Claude reviews every `fail` that is left, with the README and the output,
   before it counts as the README's mistake (**The review** below).
5. Publish the write-up. It names no projects, so there is no public leaderboard for now.

**The batch run** (`study/batch.py`). Four READMEs at a time, with 7 GB of
memory and 2 CPUs each. Every step is written once complete, so the batch can be
stopped and started at any time.

- Every `fail` is run a second time, after all others have had their first. A
  different result the second time is `unstable`, not a failure. So is a block that
  passes in one run and fails in another, other than for time or memory.
- Decided (Dec 23): a README that runs `uv pip install` without making a virtual
  environment is a failure, as uv stops with an error on any machine. The
  write-up says how many failures are this one, so that they can be subtracted
  (`fail_for_no_virtual_environment` in `summary.json`). The study counts
  every one. Since Dec 27 unrot itself doesn't blame a README that shows a plain `pip install` of
  its package, too: as with a missing uv, a new user has the package then.
  Since Dec 29 it makes one and says so in a note, and only `--strict` counts it as a failure (3.3).
- **Missing tools are a number of their own.** Decided (Dec 23), after a pilot
  in which most failures were a missing tool. A
  README that stops for want of one of the usual tools (`TOOLS` in `batch.py`:
  uv, conda, poetry, pnpm, gh, ...) is run again on the same image with all of
  them installed (`study/tools/Dockerfile`), and that result counts. So the
  headline is the READMEs that are broken even with the tools, and next to it is
  how many need a tool that they never tell the reader to install. For the
  second, `summary.json` says for each what the README says about the tool: how
  to install it, only its name, or nothing. It is a hint for the review, not a
  verdict. A README that lacks another tool still (`claude`) is `missing tool`, not
  a failure. The plan is the same in both runs, so where a README offers pip and
  uv, pip's way is the one that runs.
- What ran out of time or memory is run again on its own at the end, with 24 GB
  and all CPUs, and that result counts. The time limits stay the same.
  The study didn't do that where the slow step came after one that couldn't be tested.
- What isn't the README's fault (a clone that fails, an error in unrot) is tried
  three times, then `not tested`. While GitHub, PyPI, npm or the Ubuntu archive
  doesn't answer nothing starts, and what ran in the meantime is run again.
- A repo whose name, description or topics sound like a scanner or an attack
  tool isn't run until it has been looked at and added to `left_out.txt` or `checked.txt`.
- What is still out of time then is `out of time`, not a failure.
- Only one batch runs on a machine: it removes the containers left by another.
- One folder of results is from one version of unrot: with other code or other
  notes it refuses to go on.
- `not_verified` in `summary.json` lists, for each README, the commands that failed
  for a reason that isn't held against it. The review reads these too: a real
  failure can hide there.
- `--pilot` runs 10 from the top and 10 at random among the first 500, in a
  folder of their own. Its results don't count.

**The second full run.** Decided (Dec 24): the review of the first one found that
most failures weren't the README's fault: a sample session, a step for contributors, a
folder that the README told the reader to make. A rule for each would break others
(week 3), so what was found is written down by hand in `study/pinned.json`: the commit of each repo in the first run, so
that the notes fit, and per README the lines to skip or to stop at, with the
reason. A line got a note if it failed unfairly, or surely would once the run gets that
far; none that the review thinks is the README's mistake, or isn't sure about.
A README can pass without the lines left out, so the write-up says how many have
notes (`notes` in `summary.json`); the notes are public with the code.

**The review.** unrot's verdict is where it starts, not the result.

- A first reviewer reads the README and the outputs, also of READMEs that didn't
  fail, as a real failure can hide behind `couldn't-verify` or a pass. The write-up
  says how many of the failures were found that way.
- Decided (Dec 24): every failure that is to count is repeated without unrot on a
  plain Ubuntu 24.04, not only a random sample of 50 as planned before. The write-up
  says who repeated them.
- A second reviewer judges each of these steps without knowing the first verdict.
- Decided (Dec 24): no person repeats the failures. The reviewers are Claude agents.
  Another company's AI repeated the failures too: the first run's after reading Claude's
  findings, the second run's new ones without them. The write-up says so,
  and that a second Claude agent can share the first one's mistakes.
- Decided (Dec 24): a failure in a step for contributors ("run the tests", "build the
  docs") gives the README no verdict, in any README. The write-up says how many.
- Only shell commands count. A README's Python example that crashes isn't in the
  numbers, as unrot doesn't run it and only some were tried by chance.
- A pass often means that the install worked, not that the program does. The
  write-up says how many passes ran nothing else.

**Where the study runs.** Decided (Dec 22): on a rented machine with no secrets
on it, with extra isolation around Docker. Running strangers' commands needs
network access, so it can't be offline, and GitHub's Actions terms restrict
workloads unrelated to the repo. Decided (Dec 23): one Google Cloud
`e2-standard-8` (8 CPUs, 32 GB of memory, 200 GB disk), about $7 a day for an
expected 1 to 4 days, which a $300 Google Cloud credit should cover. It is
in a project of its own, has no service account and stops itself after 4 days.

- Docker on gVisor (`--runtime runsc`), with `--allow-suid
  --overlay2=root:self,size=35g` as the runtime's arguments: `sudo` works and
  each container has a disk limit of 35 GB (20 GB was too little for some
  READMEs). Docker's own `--storage-opt size=`
  is no use here: Docker 29's default image store ignores it without a word.
- Containers can't reach private and link-local addresses (the cloud's
  metadata server above all), the machine itself or each other. The rules are
  set again at every boot, and checked before the study starts.
- Known and accepted: Docker's `/etc/hosts`, `/etc/hostname` and
  `/etc/resolv.conf` are files on the machine itself, so a README that means to
  can write past the 35 GB there. The batch starts nothing while less than 10 GB
  are free, and a container's files go with it.
- gVisor costs some speed, about 1.3 times the time on one README with many
  pip installs, and has gaps of its own, so a failure that looks like gVisor's
  is not counted as the README's.

## 8. Repo layout (planned)

```
src/unrot/
  parser.py      # markdown -> Block
  planner.py     # Block -> Step: run, background or skip, and why
  rules.py       # commands this machine can't run: other OS, placeholder, ...
  commands.py    # which untagged and indented blocks are commands, usage syntax
  installs.py    # install commands: alternatives, installs in prose
  shown.py       # files the README shows in full, to write before a command
  script.py      # a block's text -> bash script: fence language, prompts
  processor.py   # what an error says is for another kind of processor
  retry.py       # a step again, once a missing tool or taken port is dealt with
  published.py   # what the repo publishes for Node.js, Go and Rust, and which commands it builds
  node.py        # a Node.js project's packages that the README never installs, and an older Node.js
  supply.py      # tools that unrot can install
  release.py     # the project's own program, from its releases
  libraries.py   # libraries of the system that a build needs
  runner.py      # container + persistent shell
  check.py       # output matching (shown output vs real)
  evidence.py    # whether an error shows that the README is at fault
  usage.py       # whether what the README installs can be imported, and its programs start
  refused.py     # which lines that couldn't run the project's own program doesn't take anyway
  parsers.py     # asks its parser that: runs in the container
  registry.py    # which install commands that didn't run name a package that PyPI or npm doesn't have
  examples.py    # what the Python examples use that the installed package lacks: runs in the container
  answer.py      # presses Enter when a command asks something
  verdict.py     # why a block failed: SSH key, a tool never installed
  needs.py       # what a failed command's error says is missing: API key, GPU, ...
  report.py      # one run report -> table, JSON
  annotate.py    # GitHub ::error lines, escaped
  checkout.py    # repo on the host + "does this block clone it?"
  second_look.py # the optional AI check: Claude's answer, and what counts as proof
  files.py       # what the AI check may read of a project
  fix.py         # corrections for a step that failed, by fixed rules
  suggest.py     # which of them work, and what `unrot fix` prints
  image.py       # download or build unrot-base on first use
  cli.py         # `unrot plan`, `unrot run`, `unrot fix`
  docker/Dockerfile  # the unrot-base image, shipped inside the package
tests/fixtures/    # small READMEs with their expected parse() output
study/             # labeled blocks and their score; the batch run (not shipped)
```

Python 3.11+, packaged with `pyproject.toml` for `uvx unrot`. Dependencies kept
to `markdown-it-py` and the Docker CLI (called via `subprocess`, not the
Docker SDK, which keeps the install small; tradeoff: parsing CLI output).

## 9. Week plan

- **Week 1 (done):** this doc; parser with fixture tests; base image;
  persistent-shell runner with state across blocks and timeouts; pinned
  checkout and the git wrapper; a minimal `unrot run`; four audit passes.
- **Week 2 (done):** output checks, `--json`, minimal background servers, GitHub
  Action with annotations, Node, Go and Rust in the image.
- **Week 3 (done):** the classifier rules, `unrot plan`, and a labeled block
  set (Claude's labels, not checked by a person).
- **Week 4:** study on 500 Python repos; hand checks; fix PRs start.
- **Week 5:** README GIF, unrot passes its own README, launch post.

## 10. Open questions

None. The study's machine was settled on Dec 23, 2026 (section 7).

Settled on Dec 20, 2026: Python without the PEP 668 lock and `python` ->
`python3`; normal user with passwordless `sudo`; stop at the first failure;
minimal port-based background servers in week 2; 50 hand-checked failures (changed
on Dec 24: every one is repeated, section 7),
10 min per block and 30 min per README; exit 0 with mismatched shown output
is `fail: output differs`; the Action emits annotations only; the config file
is `.unrot.toml`.

Settled on Dec 21, 2026: no uv, pipx or poetry in the image, and a README
that uses one without installing it fails with "assumes a tool the README
doesn't install" (since Dec 27 only a note for uv and pipx, since Dec 28 for all tools; `--strict` still fails); install commands found in prose are run, and the README
gets a "not copy-pasteable" note; SSH clones are not intercepted and end up
as `couldn't-verify: SSH key`.
