# Hercules SE / HMC console

A Support Element (SE) and Hardware Management Console (HMC) for the
[Hercules](https://github.com/SDL-Hercules-390/hyperion) System z emulator. It has
a 1990s workplace-desktop look: gray 3D windows, notebook dialogs with tabs on the
right, and a Views / Work Area / Tasks layout.

```
 browser ──► HMC (hmc.sh, port 9960) ──API token──► SE on server A (se.sh, 9950) ──► Hercules processes (one per image)
                     │                                               
                     └──────────────API token──► SE on server B ──► Hercules processes
 browser ──► SE console directly (same interface, one CPC)
```

* **SE**: runs on the Linux server that has Hercules. It owns one **CPC**. Each
  **image** (LPAR) is its own Hercules process, built from the image's
  activation profile.
* **HMC**: holds no Hercules. It connects to any number of SEs through each SE's
  API token, shows all their CPCs, and relays their status and messages live.

## Install

```sh
./build-hercules.sh                 # builds Hercules into /opt/hercules
pip install -r requirements.txt     # aiohttp
```

Set `HERCULES_BIN` if Hercules is installed somewhere else.

## Initial setup

1. **On each Hercules server**, run `./se.sh` (options: `--port 9950`,
   `--config ~/.hmcse/se_config.json`, `--data ~/.hmcse/se_data`). On first start
   it prints a **setup key**. Open `http://server:9950/`, enter the key, and name
   the CPC (name, machine type, model, serial) and the first administrator. The
   last page shows the SE's **API token**.
2. **On the HMC machine**, run `./hmc.sh`, open `http://hmc:9960/`, and enter the
   setup key it printed and an administrator.
3. On the HMC: **Console Actions → Add Object Definition**. Give the SE address
   (`http://server:9950`) and its API token. Repeat for each SE.
4. Define images on the SE or the HMC: Task List → **Operational
   Customization**, select the CPC, then **New Image Profile**. The notebook has
   pages for Processor (CPs, architecture), Storage, Load (address, load
   parameter, load during activation) and I/O (Hercules device statements).

## Using it

Select objects in the work area, then double-click a task, or drag the objects
onto it. Choose task lists in the **Task List** view:

| Task list | Tasks | Hercules command used |
|---|---|---|
| Daily | Hardware Messages, Operating System Messages, Activate, Deactivate, Reset Normal, Start All, Stop All, Details, System Activity | starts/ends Hercules, `sysreset`, `startall`, `stopall` |
| Recovery | Load (clear or normal), Reset Clear, PSW Restart, Interrupt, Store Status | `iplc`/`ipl`, `sysclear`, `restart`, `ext`, `store` |
| Operational Customization | Customize Activation Profiles, New Image Profile | generates `hercules.cnf` |
| CP Toolbox | Alter/Display (PSW, registers, storage), Hercules Command, System Activity | `psw`, `gpr`, `cr`, `r`, `v` |

* **Integrated 3270 Console** and **Integrated ASCII Console** (HMC only, in the
  Recovery task list): one console of each kind per image. The browser connects to
  the HMC, the HMC to the image's SE, and the SE to the image's Hercules console
  port, which listens only on 127.0.0.1. The SE accepts these sessions only from an
  HMC holding its API token.
  * 3270: a 3278 model 2 (24 x 80) display. It uses the image's SYSG device if the
    profile defines one, otherwise its first 3270 device, or the device named on
    the profile's I/O page. Keys: F1-F12 = PF1-12, Shift+F1-F12 = PF13-24, Page
    Up/Down = PA1/PA2, Shift+Esc or Pause = Clear, Esc = Reset, End = Erase EOF,
    or use the on-screen keypad.
  * ASCII: Hercules has no VT220 (SCLP ASCII) console, so this task attaches to a
    3215 or 1052 device as a line-mode terminal. Devices defined as `3215-C` or
    `1052-C` belong to the Hercules panel and can't be used here.
* **Operating System Messages** is the SCLP console (Linux `ttysclp0`). Commands
  are sent as SCP commands; tick *Priority* for priority messages.
* A **red** object has an unacceptable status (disabled wait, check stop, no
  communication). The **Hardware Messages** task flashes when there are unread
  messages.
* Roles: `operator` (daily and recovery tasks), `sysprog` (also profiles,
  Alter/Display, Hercules commands), `admin` (also users, object definitions,
  SE token). Manage users with Console Actions → User Profiles.

## Testing with Linux

`make-ubuntu-ins.py` writes a `.ins` file for an s390x kernel and initrd. Use its
path as the image's load address. The Ubuntu 20.04 s390x netboot installer
(`ports.ubuntu.com/ubuntu-ports/dists/focal/main/installer-s390x/current/legacy-images/generic/`)
boots under Hercules and runs interactively in Operating System Messages.

## Colours and icons

* **Colours:** the palette is the 16-colour VGA system colours (silver window faces,
  navy title bars, teal desktop). It's set by the CSS variables at the top of
  `web/os2.css`; change them to retheme everything.
* **Background:** on the SE, the work area and the tasks area show a tiled
  watermark. The HMC has none, because it manages several machines. Start the SE with `--background zseries|s390|s370|none|auto`. The
  default, `auto`, follows the images' architecture mode: any z/Arch image gives
  zSeries, then ESA/390 gives S/390, then S/370. Each browser can override it on
  the SE with Console Actions → Workplace Background.
* **Icons:** the built-in icons are original drawings. To use your own images, put
  them in `web/icons/custom/` and list them in `manifest.json` there, for example
  `{"cpc": "cpc.png", "hwmsg": "hwmsg.png"}`. The icon names are listed in that
  folder's README. Only use images you have the right to use. The folder is
  git-ignored, so they aren't committed with the project.

## Security notes

* Bind to a private network or put HTTPS in front (for example nginx). The SE ↔
  HMC link sends the API token as a bearer token, so use HTTPS between them
  across untrusted networks.
* A system programmer can write Hercules device statements, and those can name
  files on the SE server. Give `sysprog` only to people you would give shell
  access to the Hercules user. Shell, script and module-loading statements are
  refused.
* Run the SE as an ordinary user, not root.
