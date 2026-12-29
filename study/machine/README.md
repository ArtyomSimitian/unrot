# The study's machine

One Google Cloud machine that runs strangers' README commands in gVisor
containers (docs/design.md, section 7). It costs about $7 a day while it runs
and has no keys on it. Everything below is pasted in
[Cloud Shell](https://shell.cloud.google.com).

Cloud Shell forgets the project and zone when its tab closes. **In every new tab,
paste this first**, with the zone the machine was created in:

```
gcloud config set project YOUR-PROJECT-ID
gcloud config set compute/zone us-central1-a
```

| File | What it does |
|---|---|
| `setup.sh` | The machine's startup script: installs Docker, gVisor, uv and unrot, gets the image |
| `daemon.json` | Docker's settings: gVisor with a 35 GB disk per container, containers can't talk to each other |
| `network.sh` | Blocks private networks, the metadata server and the machine itself for containers; caps uploads |
| `check.sh` | Tries all of that from inside containers. The study doesn't start if it fails |
| `fresh.sh` | Tries unrot on READMEs that the study never looked at, apart from the study's files |
| `unrot-*.service` | The network rules, the pilot and the study, as systemd services |

## 1. Create it

The machine gets the commit that is checked out here, so it has to be on GitHub.

```
gcloud services enable compute.googleapis.com
git clone https://github.com/ArtyomSimitian/unrot ~/unrot

gcloud compute instances create unrot-study \
  --machine-type=e2-standard-8 \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=200GB --boot-disk-type=pd-balanced --no-boot-disk-auto-delete \
  --network=default --network-tier=STANDARD \
  --no-service-account --no-scopes \
  --max-run-duration=4d --instance-termination-action=STOP \
  --metadata=unrot-commit=$(git -C ~/unrot rev-parse HEAD) \
  --metadata-from-file=startup-script=$HOME/unrot/study/machine/setup.sh
```

If the zone is full, set the zone to `us-central1-b`, `-c` or `-f` and create it
again. **From here on it costs money until step 7.**

## 2. Wait for the setup

```
gcloud compute ssh unrot-study --command='cat /var/lib/unrot-study/setup-status'
```

The first time, `ssh` makes a key for you; press Enter at its questions. The
answer is `running: ...`, then `ready: ...`. After `FAILED ...`, this shows why:

```
gcloud compute ssh unrot-study --command='sudo journalctl -u google-startup-scripts --no-pager | tail -60'
```

## 3. The pilot

```
gcloud compute ssh unrot-study --command='sudo systemctl start --no-block unrot-study-pilot'
```

Its results go to `/var/lib/unrot-study/results/pilot` and don't count. If unrot needs a
fix after it, get the fix merged, then:

```
git -C ~/unrot pull
gcloud compute instances add-metadata unrot-study \
  --metadata=unrot-commit=$(git -C ~/unrot rev-parse HEAD) \
  --metadata-from-file=startup-script=$HOME/unrot/study/machine/setup.sh
gcloud compute ssh unrot-study --command='sudo google_metadata_script_runner startup'
gcloud compute ssh unrot-study --command='sudo mv /var/lib/unrot-study/results/pilot /var/lib/unrot-study/results/pilot-$(date +%s)'
```

## 4. The study

```
gcloud compute ssh unrot-study --command='sudo systemctl enable --now --no-block unrot-study'
```

It goes on when Cloud Shell closes, and picks up where it was after a restart.

## 5. Watch it

```
gcloud compute ssh unrot-study --command='
  systemctl status unrot-study unrot-study-pilot --no-pager -n 5
  for d in pilot full; do (cd /var/lib/unrot-study/results/$d/repos 2>/dev/null && echo $d: $(ls */run-1.json 2>/dev/null | wc -l) run); done
  df -h / | tail -1'
```

The log, live (Ctrl-C only stops watching):

```
gcloud compute ssh unrot-study --command='sudo journalctl -fu unrot-study'
```

`summary.json` in `results/full` counts what unrot said so far, and `to_check` in it
lists the repos that wait for a person: add each to `left_out.txt` or `checked.txt` in
`/var/lib/unrot-study/results/full` and start the study again (not while `unrot-fresh` tries READMEs: only one batch runs at a time).

If a service shows `failed`, the log says which check failed. Five failed starts
in a day are the limit; `sudo systemctl reset-failed unrot-study` lifts it.

## 6. Download the results

Do this after the pilot, after the first hour of the study, and a few times a
day: if Google suspended the project, what is only on the machine would be lost.

```
gcloud compute ssh unrot-study --command='sudo tar -C /var/lib/unrot-study --ignore-failed-read --warning=no-file-changed -czf - results' > ~/unrot-results.tgz
tar -tzf ~/unrot-results.tgz | wc -l
cloudshell download ~/unrot-results.tgz
```

## 7. Stop and delete

Stopping keeps the disk, at about $0.70 a day. The machine also stops itself 4 days
after its last start.

```
gcloud compute instances stop unrot-study
```

Start it again with `gcloud compute instances start unrot-study`; a study that wasn't
finished goes on.

Once the results are on your own computer, delete the machine **and its disk**.
This can't be undone:

```
gcloud compute instances delete unrot-study --delete-disks=all
gcloud compute disks list
```

The list should be empty. `gcloud projects delete YOUR-PROJECT-ID` then removes the
project itself.
