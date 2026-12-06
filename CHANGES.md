# What's new in HERC-SE

The Support Element and the Hardware Management Console show the section for
their own version under Console Actions → What's New.

## 1.2.0

### Console actions
- Users and Tasks: the users logged on to the console, since when, from where, and the task windows each has open; log off a session.
- Create Welcome Text: a message and a classification label on the logon window (Access Administrator).
- Console Messenger: chat with another user logged on to the same console, or broadcast to everyone logged on.
- View Console Information: the console's code level, host and versions; on the SE its CPC and Hercules build, on the HMC the Support Elements it manages.
- Network Diagnostic Information: ping another host, and the console's interfaces, addresses, routes, ARP cache and TCP connections.
- Password Profiles: password rules (length, characters, history, expiry) assigned to user IDs; the default user IDs are exempt.
- View Security Logs: logons, failed logons, user and password changes and refused requests, with the address each came from.
- Tip of the Day at logon, and this What's New window.
- Backup Critical Console Data (HMC) and Configure 3270 Emulators (HMC).

### CPCs and images
- Reset profiles, Power-on Reset, and Activate / Deactivate of a whole CPC.
- Processor types in the image profile: CPs, zAAPs, zIIPs, IFLs and ICFs, by partition mode.
- Automatic Activation and Customize Scheduled Operations.
- Export/Import Profile Data, and Backup / Restore Critical Data.
- Logical partition time offset (Clock type assignment and Time Offset page).
- Licensed mode (image profile, Hercules extension): PGMPRDOS LICENSED per partition, to run z/OS, z/VM, z/VSE or z/TPF.
- S/370 images run Hercules in basic mode (LPARNUM BASIC), as no S/370 had LPAR mode: MVS 3.8j stopped in wait 064 reason 005 under it. The SE still uses the image's partition number (MIF image ID, PCHID views).
- Operating system console (image profile, I/O page): an S/370 image sends Operating System Messages commands and Automatic Operator replies to its integrated console (3215-C or 1052-C, with its Hercules command prefix) instead of SCLP, which S/370-era systems do not have, so Operators can enter MVS 3.8j, VM/370 and DOS/VS commands. The console's output is shown without the prefix and each command once; anchored Automatic Operator rules match the messages as shown (an anchor on a Hercules message, `^HHC...`, or one already followed by the prefix is left alone); Hercules' prompts and input echoes for that console stay out of Hardware Messages. Automatic by default (SCLP for ESA/390 and z/Arch); SCLP or a particular console can be chosen. SE0085W when the console cannot be used.
- Hercules' configuration errors at activation (a refused statement, HHC01441E; a device that failed, HHC01463E) are shown in Hardware Messages. The query the SE runs after starting Hercules read its whole start-up output and kept it out of the log, errors included; the information and routine warnings still stay out.
- Fixed: a line of Hercules output longer than 64 KiB stopped the SE reading that output (silently), and once Hercules had written enough more, Deactivate could wait for ever for Hercules to end. Such lines are now skipped. SDL Hyperion `develop` builds from January to April 2026 write the SE's status stream with no line ends and set this off within minutes.
- Local 3270 devices: 3270s and 3287s on any channel path but an OSC one (such as MVS 3.8's master console at 010 on channel 0) can be served by the SE to TN3270 clients while the image is active. The profile's I/O page names the devices and the port; the LU name picks the device. Off by default (SE0086I, SE0087W).
- S/370 partition mode (CPs only), linked to the S/370 architecture mode both ways; older S/370 profiles read as S/370 mode. For S/370 images, Change Removable Media and Integrated 3270 Console do not apply (SCLP), and Load from Removable Media or Server does not offer to assign the media for the operating system.
- Media Library: a file named for any DASD device type Hercules supports is DASD, including the S/370-era `.2314`, `.2311`, `.2305`, `.3340` and `.3375` and the FBA `.3370`, `.9336` and others.
- Load: store status and a time-out value; Load from Removable Media or Server.
- Change Removable Media: swap the software in an active image's virtual DVD drive (sclproot), for example to the z/VM RSU media when the installation asks for it, without loading again.
- Logical Processor Add, and Stop on CP Address Match in the CP Toolbox.
- Change Object Definition (HMC): a defined CPC's SE address, API token or name.
- Storage Information and Global OSA Status on the SE.

### Channels, I/O and media
- Channel paths (CHPIDs), Configure Channel Path On/Off and Channel Problem Determination.
- OSA Advanced Facilities, OSA/SF and OSC (OSA-ICC) channels, with 3215 mode.
- Shared OSC (OSA-ICC) channels in IOCP Mode: one configuration and one port for a channel the partitions share, each session going to the partition its CSS and MIFID name.
- Fixed: an OSA-ICC session started before the client's TN3270E FUNCTIONS negotiation had ended, so x3270, c3270 and s3270 dropped the logo and their keyboard stayed locked (s3270's Connect() did not return). The card now answers FUNCTIONS before it sends the logo or any host data, and waits at most 2 seconds for a client that does not negotiate FUNCTIONS.
- Fixed: an OSA-ICC client could reach another 3270 device of the image than its session's (the integrated 3270 console's included) with a terminal type that held an `@` and a NUL: the card passed the type to Hercules, which takes a device number from it. A terminal type that is not a plain `IBM-...` name is now refused (TN3270E: DEVICE-TYPE REJECT, INV-DEVICE-TYPE).
- Shared OSA-Express (OSD, OSE) channels in IOCP Mode: the partitions' interfaces are joined on a host bridge, the channel's port (layer-3 QDIO interfaces are routed); one OSA/SF configuration for a shared OSE channel; Shared port settings for the host's address on the port and an uplink interface. Needs CAP_NET_ADMIN in the SE (SE0083W warns when it is missing). A fifth Hercules patch (tuntap.c) keeps a Hercules that runs as a normal user from failing to open its network interfaces.
- Tree style user interface (User Settings → UI Style), as in the operations guides: a task bar, a navigation pane (Welcome, System(s) Management with each CPC's processors, channels and partitions, Custom Groups, SE/HMC Management, Service Management, Tasks Index) with a status bar, and a work pane with resource tabs, a sortable and filterable table and a tasks pad. The classic style stays the default; the Access Administrator's Console Default User Settings task sets the console's default style and whether users may change theirs.
- HMC Web Services API (HMC 2.14.1, API version 2.37) for classic-mode CPCs, on HTTPS port 6794: logon sessions, CPC and logical partition properties, reset, image and load activation profiles, Activate and Deactivate of CPCs and partitions, Load, Start, Stop, Reset Normal/Clear and PSW Restart as asynchronous jobs, OS commands and messages, hardware messages. Customize API Settings (HMC) enables it and lists the users and client addresses allowed. Tested with IBM's zhmcclient.
- Serially shared tape: a tape file is used by one partition of the CPC at a time. Activation and Configure Channel Path On attach a drive whose file another partition holds with no tape (SE0084W); Mount Media refuses it, names the partition that has it, and can mount a drive's configured file (image profile or IOCDS device map).
- The Media Library, Mount Media and Add Device.
- DASD Shadow Files (Hercules extension): checkpoint a compressed DASD volume, then back the changes out or commit them.
- Automatic Operator (Hercules extension): rules in the image profile that answer operating system and Hercules messages with a reply, a priority message or a Hercules command.
- System I/O Configuration Analyzer, Monitors Dashboard and a reworked System Activity.
- Customize Activity Profiles: system activity profiles choose the partitions, processors and channel paths System Activity shows, with high-usage thresholds; System Activity shows each partition's peak rates from Hercules (maxrates).
- Integrated 3270 and ASCII Consoles (HMC).
- IOCP Mode: Input/Output (I/O) Configuration with IOCDSs A0-A3 built from IOCP statements, a device map, and the IOCDS chosen in the reset profile defining every partition's I/O.
- Shared I/O: DASD shared by several partitions through a device controller (a Hercules shared device server), from the reset profile's Shared I/O page.
- Shared DASD Server (HMC, Hercules extension): volumes kept by the HMC and shared by partitions of different CPCs, reached through each SE's existing link (API token), with no new network port.
- CTC connections between partitions (Hercules CTCE): the image profile's CTC page in Profile Mode, FCTC control units paired by CUADD and unit address in IOCP Mode, and CTC Connections (HMC) between partitions of different CPCs, carried through each SE's link. A fourth Hercules patch makes CTCE listen on 127.0.0.1 only (SE0081W warns when it does not).

### Workplace
- The classic style interface of the SE and HMC operations guides: Views, Work and Tasks areas, task ring, Books and Help.
- Default user IDs and user roles; task lists and console actions show only what a user's roles allow.
- Single Object Operations: the SE workplace inside the HMC.
- Window List (Ctrl+Esc), User Settings, object locking and acceptable status.
