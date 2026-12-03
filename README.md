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
   the CPC (name, machine type, model, serial). Setup creates the default user
   IDs (see *User IDs and roles* below). The last page shows the SE's **API token**.
2. **On the HMC machine**, run `./hmc.sh`, open `http://hmc:9960/`, and enter the
   setup key it printed.
3. On the HMC, log on as ACSADMIN: Task List → **Object Definition → Add Object Definition** (or drag
   the *CPC Manual Definition* template from the Undefined CPCs group onto it).
   Give the SE address (`http://server:9950`) and its API token. Repeat for each SE.
4. Define images on the SE or the HMC: Task List → **Operational
   Customization**, select the CPC, then **New Image Profile**. The notebook has
   pages for Processor (CPs, architecture), Storage, Load (address, load
   parameter, load during activation) and I/O (Hercules device statements).

## Using it

The workplace follows the classic style user interface of the Support Element and
HMC operations guides: Views (upper left), the work area (lower left) and the tasks
area (right), with resizable borders.

* **Starting tasks:** select objects (or a whole group), then double-click a task,
  select it and press Enter, drag the objects onto the task, or drag the task onto
  an object. Right-click an object for Details, Toggle lock and every task list as
  a cascaded menu; right-click an empty spot for Select all, Lock all, shortcuts to
  the views, and Style Settings.
* **Groups:** on the SE, *CPC* and *Images*; right-click an image and choose
  **CPs** to see its processors. On the HMC, *Defined CPCs*, *CPC Images*,
  *Undefined CPCs* and your own groups (Daily → Grouping). An icon for the HMC
  itself appears while it has hardware messages, for example a lost SE link.
* **Views:** Groups, Exceptions, Active Tasks, Console Actions, Task List, Books
  (this guide and the Hercules manuals, when they are installed on the server)
  and Help (double-click it, or drag it onto any icon).

| Task list | Tasks | Hercules command used |
|---|---|---|
| Daily | Activate, Reset Normal, Deactivate, Start All, Stop All, Details (HMC: also Grouping) | starts/ends Hercules, `sysreset`, `startall`, `stopall` |
| CPC Recovery (HMC: Recovery) | Start All, Stop All, Reset Normal, Reset Clear, Load, PSW Restart, Interrupt (HMC: also the integrated consoles, Single Object Operations) | `sysclear`, `iplc`/`ipl`, `restart`, `ext` |
| CPC Operational Customization | Customize Activation Profiles, New Image Profile | generates `hercules.cnf` |
| CPC Configuration (SE) | Details | |
| CP Toolbox (SE) | Start, Stop (single CPs), Alter/Display, Store Status, PSW Restart, Interrupt, Hercules Command | `cpu`, `start`, `stop`, `psw`, `gpr`, `cr`, `r`, `v`, `store` |
| Object Definition (HMC) | Add Object Definition, Remove Object Definition | |
| Monitor | System Activity | |

Every task list also has Hardware Messages and Operating System Messages.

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
* **Status:** each object's acceptable statuses are set on the Acceptable Status
  page of its Details (default: Operating; *Save as default* applies to every
  object of that type). The Views area turns red when an object goes to an
  unacceptable status, and green again once you open the Exceptions view; the
  Exceptions icon stays red until the exceptions clear. An object's icon shows
  its status colour, blue for hardware messages and cyan for operating system
  messages (top and bottom halves when both). The message tasks flash.
* **Object locking:** lock an object (Toggle lock, Lock all, or Lock out
  disruptive tasks in its Details) to stop Activate, Deactivate, Load, the
  resets, PSW Restart and Stop being performed on it. Console Actions → Support
  Element (or Hardware Management Console) Settings → Object Locking Settings can
  lock everything automatically and relock after each task.
* **User Settings** (Console Actions): single object selection (on by default),
  hover help, console actions order, and the status colours or gray patterns.
  Settings and locks are kept for each user.
* You cannot log off while task windows are open. Closing the workplace window
  logs off too, back to the logon window.
* **Window List** (Ctrl+Esc, or Window List on any window's system menu), as on
  OS/2: every open window, including minimized (hidden) ones and windows behind
  the workplace. Double-click or Enter shows a window; right-click for Show, Hide,
  Close, Tile and Cascade. (On Windows, Ctrl+Esc opens the Start menu instead, so
  use the system menu.)
* **Single Object Operations** (HMC, Recovery task list or a CPC's right-click
  menu): opens the selected CPC's Support Element workplace in a window on the
  HMC. The HMC opens the session on the SE with the SE's API token, as your HMC
  user and with your HMC user roles, so no SE password is needed and the browser only
  talks to the HMC. Logoff in that window ends the session.

## User IDs and roles

As in the operations guides (Appendix A, *Tasks and default user IDs*), first-run
setup creates five default user IDs, each with the user role of the same name:

| User ID | Password | User role | Can do |
|---|---|---|---|
| OPERATOR | PASSWORD | Operator | Messages, Activate, Deactivate, Reset Normal/Clear, Load, Mount Media, integrated consoles, view activation profiles |
| ADVANCED | PASSWORD | Advanced Operator | Operator tasks, plus Start/Stop All, PSW Restart, Interrupt, CP Start/Stop, Object Locking Settings |
| SYSPROG | PASSWORD | System Programmer | Advanced Operator tasks, plus Customize/Delete Activation Profiles, Media Library, Store Status, Alter/Display, Hercules commands, OSA Advanced Facilities and OSA/SF, Grouping, SE API token |
| ACSADMIN | PASSWORD | Access Administrator | User Profiles, Add/Remove Object Definition, Grouping, SE API token. It cannot operate the hardware. |
| SERVICE | SERVMODE | Service Representative | Hardware tasks as the system programmer, except customizing profiles and Grouping; Add Object Definition |

Everyone can view messages, details, console events and System Activity, use
Single Object Operations, User Settings and Change Password. Letter case is not
significant in the default user IDs or their default passwords. To set your own
password for all five at setup, enter one on the setup page; change them later with
**Change Password** (each user) or **User Profiles** (ACSADMIN), where a user can
be given several roles. Tasks a user's roles do not allow are not shown in the
task lists, and the servers refuse them.

Consoles set up by an earlier version keep their users: an `admin` user becomes an
Access Administrator, so log on as it and use User Profiles to define a System
Programmer to operate the hardware.

## Channels and hardware

* **CHPIDs** (right-click an image > CHPIDs): the image's channel paths, labelled
  CSS.CHPID (`0.05`). Hercules puts each device on the channel path of its device
  number's high byte, so device 0580 is on CHPID 05. A path's status is Operating,
  Stopped (configured off) or Not activated, with the usual exception colours and
  Acceptable Status.
* **CHPID Operations** task list:
  * **Configure Channel Path On/Off** (Advanced Operator, System Programmer): select
    paths, Toggle, Apply. Off detaches the path's devices from the image; on attaches
    them again from the profile, with any media mounted since. The operating system
    is told of both, as for a real channel path. It is a disruptive task, so object
    locks apply.
  * **Channel Problem Determination**: the devices on a path with their status,
    mounted media, I/O count and Hercules' own device information.
* **OSA channels.** Hercules emulates the OSA-Express in two modes. A QETH device
  group is an OSD channel (QDIO), e.g. `0400.3 QETH chpid F0 ifname qeth0`; an LCS
  device group is an OSE channel (non-QDIO), e.g. `0E20.2 LCS -n /dev/net/tun
  192.168.201.2`. **Add Device** on a profile's I/O page writes either. The host
  needs `/dev/net/tun` and the right to create tap interfaces.
  * **OSA Advanced Facilities** (System Programmer, Service; CHPID Operations, or
    the Advanced Facilities button in a channel path's Details). It lists the OSA
    channels of the selection, and works on one that is online. Its choices:
    * View code level.
    * Card trace/log/dump facilities: Hercules `qeth`/`ctc debug`, with the trace
      records in Hardware Messages.
    * Card specific advanced facilities: query port status, view port parameters,
      display or alter the MAC address, and display or alter OAT entries.

    The MAC address is kept in the device statement and used from the next
    activation, or after Configure Channel Path Off and On. Enabling or disabling
    ports, setting the card mode and OSA-ICC are not emulated, and are shown
    greyed out.
  * **OSA/SF** customizes the OSA Address Table of an OSE channel. It has three
    notebook pages:
    * OAT Entries: IP entries take an even/odd device pair each, with an optional
      home IP address and PRI/SEC default router; SNA entries take one device each.
    * MAC Addresses: HWADD per port.
    * Routes: ROUTE per port.

    Every device of the channel must be in exactly one entry: Hercules sizes the
    card's device group from the table and does not start the card otherwise.
    **Save** writes the table to `<data>/oat/<image>-<chpid>.oat` and points the
    LCS statement's `-o` option at it. The table is used from the next activation,
    or straight away with **Save and Activate**, which configures the channel path
    off and on. An OSD channel builds its OAT as the operating system registers
    addresses, so OSA/SF shows those addresses and does not change them.
* **Change Management > System Information** (everyone): the CPC's machine type,
  model and serial number, the Hercules build that emulates it, the host machine
  (processor, cores, memory, load, data disk) and each image's CPs, storage,
  devices and CHPIDs.

## Tapes, DASD and other media

Each CPC has a **media library**: the tape, DASD and card image files its images
use, kept on its Support Element (in `<data>/media`, e.g. `~/.hmcse/se_data/media`).
The HMC passes everything through to the right SE, streaming large files.

* **Media Library** (SE: CPC Configuration; HMC: Operational Customization; select
  a CPC or image): **Upload** files from your computer (or drop them on the list),
  **New DASD** (3390 models 1, 2, 3, 9, 27 or 3380 J, E, K, compressed `.cckd` by
  default, optionally formatted for Linux), **New Tape** (a standard-labelled
  scratch tape, or an empty unlabelled one), **Download** (for example a tape a job
  wrote) and **Delete**. A file mounted on an active image cannot be deleted.
  File types follow the extension: `.cckd .ckd .fba ...` DASD, `.aws .het .fkt` tape,
  `.txt .jcl .ebc` cards, `.prt .lst` printer output.
* **Add Device...** on the I/O page of an activation profile: device number, type
  (3390/3380 DASD, 3490/3480/3420/3590 tape, 3505 reader, 3525 punch, 1403 printer,
  consoles) and a file from the media library. It writes the device statement, e.g.
  `0580 3490 *` for a tape drive with no tape mounted.
* **Mount Media** (Recovery, on an active image): the image's devices and what is
  mounted on each. Select a device and a file, then **Mount**; **Unload** empties a
  tape drive. Options are passed to Hercules (e.g. `ro`, or `ascii eof` for a card
  reader). This uses Hercules' `devinit`, so the operating system sees the volume
  change as it would on real hardware.

Who can do what follows Access Removable Media in the guide: System Programmer and
Service Representative manage the library; the Operator roles can also mount and
unload media. Files can be anywhere the SE's user can read, but only files in the
media library are offered in these windows.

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
  the SE with Console Actions → Support Element Settings → Workplace Background.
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
  files on the SE server. Give the System Programmer role only to people you would
  give shell access to the Hercules user. The Service Representative role can enter
  Hercules commands, so treat it the same way. Shell, script and module-loading statements are
  refused.
* Run the SE as an ordinary user, not root.
* The default passwords are published in the guides. Enter your own password at
  setup, or change all five default user IDs' passwords before the console is
  reachable from a network.
