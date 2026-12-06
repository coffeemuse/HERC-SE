# HERC-SE: Gaps in System/370 Support

## Summary

MVS/CE v4.1.0 (MVS 3.8j) runs as an S/370 image under HERC-SE 1.2.0 with one profile workaround. IPL, TSO logon through the emulated OSA-ICC, operator commands and a card-reader job all worked. Four gaps stop HERC-SE from being a natural console for 370-era systems; each is a small, contained change.

| # | Gap | Effect on a 370 guest | Workaround without the fix | Where the fix is |
| --- | --- | --- | --- | --- |
| 1 | HERC-SE always runs Hercules in LPAR mode (`LPARNUM nn`) | MVS 3.8j stops in disabled wait 064, reason 005, during NIP | Add `LPARNUM BASIC` to the profile's extra statements | `hmcse/hercules.py`, `build_config()` |
| 2 | Operating System Messages sends SCLP commands | MVS commands are refused; only System Programmers can issue them | Hercules Command task with a `/` prefix | `hmcse/os_console.py`, `hmcse/hercules.py`, `hmcse/hao.py`, `web/app.js` |
| 3 | Only channels holding nothing but 3270/3287 devices become reachable consoles | The master console at 010 (on channel 0 with unit-record devices) cannot be reached | Run MVS on its 3215 alternate console at 009 | `hmcse/local3270.py`, `hmcse/se_server.py`, image profile I/O page |
| 4 | OSA-ICC sends its logo before TN3270E negotiation finishes | x3270-family clients discard the screen and the keyboard stays locked | Connect in plain TN3270 mode (`N:host:port`) | `hmcse/osc.py` `ClientLink.accept()` |

The gaps were found with HERC-SE 1.2.0 as released, in its container setup. The fixes are on the `s370-support` branch; the table below tracks them.

The S/370 changes are gated on the S/370 architecture mode or are off by default, so ESA/390 and z/Architecture images run as before. Three things are not gated, and none changes how an image runs: the Media Library's DASD extensions (item 5), the Automatic Operator's *Test* ignoring a message's leading blanks, and the new profile fields, which are empty by default. Gap 4, item 6 and the fix found in testing apply to every architecture mode, and each has its own pull request.

## Progress

| Item | Change | Status |
| --- | --- | --- |
| Gap 1 | `LPARNUM BASIC` for S/370 images | Done. MVS/CE v4.1.0 IPLed under Hercules 4.10 from the generated configuration: TSO started (IKT005I); the old `LPARNUM 02` header still gives wait 064 reason 005. ESA/390 and z/Arch keep their partition number. Through an SE: MVS reached IKT005I with no disabled wait. |
| Gap 2 | Operating system console setting: SCLP or integrated 3215-C/1052-C | Done. Through an SE running MVS/CE v4.1.0: an Operator's command was answered, an anchored Automatic Operator reply rule fired, nothing reached SCLP; an ESA/390 image still uses SCLP. |
| Gap 3 | Local 3270 devices served by a TN3270 listener | Done (design below). Through an SE running MVS/CE v4.1.0 with s3270 on 010 as LU 0010: TN3270E session with the keyboard unlocked, IEA101A answered on the 3270, `K S,DEL=RD` typed there answered there (IEE163I); `D T` typed there is read by MVS, but its IEE136I did not come within 30 s: with the 3270 as master console, VTAM's IEA000I messages for the 32 unconnected 3270s at 0400-041F fill it, and MVS then writes no more messages anywhere (009 and the hardcopy log, which Hercules writes without the SE, stop at the same time), so that is MVS console behaviour, not the relay; a second client for 0010 and a client with no LU name refused; 0009 (3215-C) and 0400 (OSA-ICC channel) left out with SE0087W; plain TN3270 reconnect; Deactivate ends the session and closes the port. An ESA/390 image without the fields logs nothing new. |
| Gap 4 | TN3270E FUNCTIONS before the logo | Done in its own pull request: branch `osa-icc-tn3270e-functions` (from `dev`, commit "OSA-ICC: answer TN3270E FUNCTIONS before sending the logo"); affects every OSA-ICC session, not only S/370. The same commit is on this branch too, because gap 3 relies on it (see below); git skips the copy when this branch is rebased onto `dev` after that pull request is merged. See the fix below. |
| Found in review | A client's terminal type could name another device | Done in gap 4's pull request (commit "OSA-ICC: refuse a terminal type that is not a plain IBM-... name"); the fault was in the OSA-ICC before this work, and gap 3's local 3270 server shared it. A copy is on this branch, skipped at the rebase like gap 4's. See gap 4 below. |
| Item 5 | Media Library DASD extensions | Done. The extensions now follow `DASD_TYPES`, so the FBA types (`.3370`, `.9336` ...) are covered too. MVS/CE's `sortw1.2314` is listed as DASD by an SE. |
| Item 6 | Hercules configuration errors in Hardware Messages | Done in its own pull request: branch `hercules-startup-errors` (from `dev`), because it applies to every architecture mode. A copy is on this branch (commit "Show Hercules configuration errors in Hardware Messages"), to be skipped by hand when this branch is rebased. Cause: the `devlist 0000` query the SE runs right after starting Hercules read its whole start-up output, errors included, and kept it out of the log. Its errors (severity E and S) are now hardware messages; information and routine warnings stay out. Through an SE: a bad statement gave HHC01441E, a missing volume HHC00401E and HHC01463E; a z/Arch image with a good configuration shows the same Hardware Messages as before. |
| Found in testing | The SE stopped reading Hercules' output after a line longer than 64 KiB, and Deactivate could then hang | Done in its own pull request: branch `fix-long-output-lines` (from `dev`). Not S/370 specific. A copy is on this branch too, because the S/370 tests need it. It was applied by hand here (this branch had restructured `_read_log`), so the rebase onto `dev` after that pull request is merged stops in `hmcse/hercules.py` at "S/370 images send operating system commands to their integrated console"; the copy is then skipped by hand. See below. |
| Item 7 | S/370 partition mode; z-only tasks for S/370 images | Done. An S/370 mode (CPs only) linked to the S/370 architecture mode both ways. Change Removable Media and Integrated 3270 Console are greyed for S/370 images, as tasks that do not apply are; Load from Removable Media stays (its `.ins` load works in S/370 mode, tested) without the SCLP "assign" choice. Integrated ASCII Console stays: its 3215 stand-in may serve an S/370 guest (not tested). Checked through an SE and in a headless browser. |

## Test setup

There were two setups. The gap analysis (this section, and each gap's description) used the container setup below, with HERC-SE 1.2.0 unchanged. The fixes were then built and tested with an SE run from the working tree on Linux: Hercules from SDL Hyperion `develop` (commit `ad45f430`, 4.10.0), s3270 4.3, Python 3.14.4 and the same MVS/CE volumes; the Progress table and the "As built" and "Fix" paragraphs report those tests.

The gap analysis used HERC-SE's own container setup from the `docker` branch: two Support Elements and one HMC, with Hercules built from SDL Hyperion `master` with HERC-SE's five patches. It ran under Docker Desktop on an Apple silicon Mac (arm64).

- **Guest:** MVS/CE v4.1.0, from the `MVSCE.release.v4.1.0.tar` asset of the [MVS-sysgen/sysgen v4.1.0 release](https://github.com/MVS-sysgen/sysgen/releases/tag/v4.1.0) (237 MB, published 17 Nov 2026).
- **Volumes:** the release's 3350, 3380, 3390 and 2314 files, copied into SE 1's Media Library (`/data/se_data/media`).
- **Image profile MVSCE on CPC 03E5DE:**
  - Built from MVS/CE's `conf/local.cnf`: architecture S/370, 2 CPs, 16 MB, CPU model 0148, OS tailor QUIET.
  - Extra statements: `SYSEPOCH 1900`, `CODEPAGE 819/1047`, `DIAG8CMD ENABLE ECHO`, and the three `FACILITY ENABLE` lines MVS/CE uses.
  - The same devices as `local.cnf`, with file paths pointing into the Media Library. The NJE38 `TCPNJE` line was left out.
  - Automatic Operator rules copied from MVS/CE's `mvsce.rc`: answer the `/` prompt for the 009 console, and reply `/r 0,noreq` to `$HASP426`.
- **Operations exercised:**
  - Activate, then Load from 0150.
  - Operating System Messages, Hercules Command and Mount Media.
  - An OSA-ICC configuration for the TSO terminals on channel 04.
  - A TSO logon with s3270 4.x.
- **Control:** MVS/CE's unmodified `local.cnf` and `mvsce.rc` in plain Hercules in the same container. MVS reached `TSO STARTED`, so the Hercules build itself is not at fault.

## What already works for 370-era systems

With the workaround for gap 1, these worked with MVS/CE and need no change:

| Feature | Result with MVS/CE |
| --- | --- |
| S/370 architecture mode in the image profile | Accepted; `ARCHMODE S/370` written to `hercules.cnf` |
| Activate and Load (IPL) from 0150 | SE0030I load completed; RAKF, JES2, VTAM and TSO started |
| Operating System Messages (reading) | Shows the full 3215-C (009) console log, from IEA101A onward |
| Automatic Operator | Answered the 009 input prompt and `$HASP426` with no operator |
| OSA-ICC TN3270 server on an all-3270 channel (0400-041F) | MVS/CE logon screen; TSO logon as IBMUSER reached READY |
| Mount Media on a card reader | `hello.jcl` mounted on 00C with `ascii eof`; JES2 ran it in under a second |
| Printer output in the Media Library | 1403 at 00E wrote `prt00e.prt`, downloadable from the library |
| Automatic DASD shadow files | `sf=` added to every compressed volume. No shadow file exists until a checkpoint (`sf+`), so MVS wrote to the volumes themselves; checkpoint and back-out not exercised |
| Hercules Command with a `/` prefix | `/D A,L` answered with IEE102I |

HERC-SE's operating model still fits a 370 shop: image profiles, roles, object locking, scheduled operations, backups and a browser console reachable from anywhere.

## Gap 1: LPAR mode stops MVS 3.8j during IPL

MVS 3.8j will not IPL in an HERC-SE image as configured, because `build_config()` always writes `LPARNAME` and `LPARNUM nn`. That puts Hercules in LPAR mode, which no S/370 machine had. MVS answers IEA101A and opens its page data sets, then both CPs enter disabled wait `00020000 80050064` (IEA304W, wait 064 reason 005). HERC-SE reports SE0031E.

**How it was isolated.** The generated `hercules.cnf` was run in plain Hercules with one HERC-SE statement removed at a time. MVS reached `TSO STARTED` only when `LPARNUM` was gone.

| Variant of the generated config | Result |
| --- | --- |
| As generated (`LPARNUM 02`) | Wait 00050064 |
| Without `CPUSERIAL`, `MAXCPU`/`ENGINES`, `PGMPRDOS`, `PANOPT` or `OSTAILOR` (each alone) | Wait 00050064 |
| `LPARNUM 02` with 1 CP | Wait 00050064 |
| `LPARNAME` only, no `LPARNUM` | TSO started |
| `LPARNUM BASIC` | TSO started |
| `LPARNUM 02`, then `LPARNUM BASIC` later in the file | TSO started |

So the problem is LPAR mode itself, not the number of CPs. The HERC-SE `sf=` shadow files were also tested separately and are not involved.

**Workaround.** Add `LPARNUM BASIC` to the image profile's extra statements. They are written after the generated header, so this one overrides the generated `LPARNUM`.

**Suggested fix.** In `build_config()`, write `LPARNUM BASIC` when `archmode` is `S/370`, and keep `LPARNAME` for display. The profile's partition number should still feed the SE's own uses (OSA-ICC MIFID, PCHID numbering), which do not depend on Hercules' mode. An optional *Basic mode* checkbox would also help ESA/390 guests from before PR/SM.

**As built.** `build_config()` writes `LPARNUM BASIC` for an S/370 image and the profile's partition number for every other one. There is no *Basic mode* option for ESA/390 images.

## Gap 2: operator commands go to a console S/370 guests do not have

The Operating System Messages window shows an S/370 guest's console, but its Command field cannot send to it. `HerculesImage.os_command()` sends text as an SCLP command (`.text`, or `!text` with *Priority*). SCLP came later, with the System/390 era; MVS 3.8j, VM/370 and DOS/VS do not use it. Hercules refuses the command:

```
> D A,L
HHC00002E SCLP console not receiving operator commands
```

The same command through the Hercules Command task as `/D A,L` reaches the integrated 3215-C console at 009, and MVS answers with IEE102I. But the Hercules Command task is limited to the System Programmer role, so an Operator or Advanced Operator cannot enter an MVS command at all.

The Automatic Operator has the same split. Its *reply* action uses SCLP and does nothing on an S/370 guest, so MVS/CE's rules had to use the *command* action with a `/` prefix.

**Workaround.** System Programmers use Hercules Command with `/`. Automatic Operator rules use the *command* action.

**Suggested fix.** Add an *operating system console* setting to the image profile: *SCLP*, or *integrated console (3215-C / 1052-C)*. Default it to the integrated console when the architecture is S/370 and the profile defines a `3215-C` or `1052-C` device. With that setting:

- `os_command()` sends `/text` instead of `.text`, and *Priority* is hidden.
- The Automatic Operator's *reply* action sends `/text`.
- The Operator roles keep their usual Operating System Messages permission. They need no Hercules Command access.

**As built.**

- *Operating system console* on the image profile's I/O page: Automatic (the default), SCLP, or one of the profile's 3215-C or 1052-C devices. Automatic is an S/370 image's lowest-numbered 3215-C or 1052-C, and SCLP for every ESA/390 and z/Arch image, so existing profiles behave as before (`hmcse/os_console.py`).
- At activation, before the Automatic Operator rules go to Hercules, the SE asks Hercules for the console's command prefix (`devlist`). The prefix is the device statement's argument, `/` by default, and may be longer than one character. If the console cannot be used, commands go to SCLP and SE0085W says why.
- Commands from Operating System Messages (SE and HMC) and the Web Services API's Send OS Command are sent with the prefix. *Priority* is hidden for these images, and a priority flag is ignored: a 3215 has no priority messages.
- Hercules writes every line of the console's output with the prefix in front, and echoes input on a line of its own after HHC00013I. The window shows the output without the prefix and each input once (`> D A,L`), whether it came from the window, an Automatic Operator rule or a `/` command in Hercules Command.
- Hercules' prompt for input on the console (HHC00010A, at every read) and its echo of input (HHC00013I, at every command and Automatic Operator reply) are kept out of Hardware Messages: they are console traffic, not hardware events, and the window already shows the input. `SHOW_OS_CONSOLE_PROMPTS` in `hmcse/hercules.py` shows them again. Other consoles' prompts, and every SCLP image, are unchanged.
- Automatic Operator *reply* and *priority* rules are entered on the console. Hercules matches the logged line, prefix included, so the SE adds the prefix to each `^` anchor (`^IEA101A` becomes `^/ *IEA101A`): a rule is written against the messages as the window shows them. An anchor on a Hercules message (`^HHC...`), which has no prefix, is left as it is, and so is one the prefix already follows (`^/ *IEA101A`, as a rule had to be written before). The rule editor's *Test* now ignores leading blanks, as Hercules does.
- Tests: `tests/test_os_console.py`, `tests/test_image_os_console.py` and `tests/test_hao.py`, which include guards for the SCLP behaviour. Through an SE running MVS/CE v4.1.0 (S/370, the console left on Automatic): OPERATOR's `D T`, sent with *Priority* ticked, was answered with IEE136I; the anchored rule `^IKT005I TCAS IS INITIALIZED` replied `D A,L` and MVS answered with IEE102I; nothing reached SCLP. An ESA/390 image with a 3215-C still sent its commands to SCLP.

## Gap 3: the 3270 master console at 010 cannot be reached

MVS/CE's master console, the 3270 at 010, has no way in from outside the SE. HERC-SE gives clients a 3270 only through an OSC (OSA-ICC) channel: `osc_mode()` treats a channel path as OSC only when every device on it is a 3270 or 3287. Hercules places 0010 on channel path 00, together with the 3215-C at 009, readers at 00C, 01A and 01C, punches at 00D and 01D, and printers at 00E, 00F and 015. So channel 00 is not an OSC channel. Hercules' own console port, which would serve 0010 directly, listens only on 127.0.0.1 inside the SE.

This layout is normal for a 370. Local consoles and unit-record devices shared channel 0, and the console address is fixed in the MVS, VM or DOS sysgen, so it cannot simply be renumbered.

The HMC's Integrated 3270 Console does not help either. It uses a SYSG device, which needs operating system support that 370-era systems lack.

In the test, MVS carried on using the 3215-C at 009 as its console, so the system was usable through gap 2's workaround. A real 370 operator would expect the 3270 master console, with its full-screen display and PF keys.

**Possible workaround (untested).** In IOCP Mode, the IOCDS decides each device's channel path. An IOCDS could put 0010 alone on a `TYPE=OSC` path, and give it an OSA-ICC session.

**Suggested fix.** Add a *local 3270 devices* list to the image profile's I/O page, by device number, like the existing *OSA-ICC 3215 channels* field. The SE would serve those devices from a TN3270 listener on any channel, with LU names and client IP filters as OSA-ICC sessions have (as built, the LU name is the device number, and client IP filters are left for later: see the design). For 370 images this stands in for a local 3274 control unit, the authentic attachment for that era, rather than OSA-ICC, which 370s never had.

### Gap 3 design

Chosen: the SE serves local 3270s itself (rather than the HMC's Integrated 3270 Console opening the master console, which would reach one device per image and only from an HMC). Letting OSA-ICC take the 3270s of a mixed channel was ruled out: it changes what an OSC channel is for every architecture mode. So was opening Hercules' console port to the network, which bypasses the SE's access control.

- **Profile, I/O page.** *Local 3270 devices*: device numbers or ranges (`0010`, `00C0-00C3`). *Local 3270 port*: the port the SE listens on while the image is active (`3271`, or `address:port`; all addresses when no address is given). Both empty by default, which leaves an image as before; any architecture mode may use them.
- **Which devices.** At activation each device named must be a 3270 or 3287 of the image (in IOCP Mode, of the IOCDS) on a channel path that is not an OSA-ICC (OSC) channel, whose devices the OSA-ICC session table owns. Others are left out with a hardware message.
- **Choosing a device.** The LU name is the device number (`0010`, `010` and `10` all name 0010): TN3270E clients give it with CONNECT, TN3270 clients as `IBM-3278-2@0010`, as for plain Hercules. Without one, a client gets the first free device of the list that suits it (a 3287 for a printer terminal type, otherwise a 3270). A device in use, unknown, or on a channel path configured off is refused (TN3270E DEVICE-TYPE REJECT).
- **The session.** The SE connects the client to its device on Hercules' console port, with the client's terminal type, and ends that connection when the client leaves: as plain Hercules does, so the operating system sees the terminal come and go. Hercules' own screen naming the device is passed through, as with plain Hercules; a local 3274 had no OSA-ICC logo.
- **TN3270E.** The client's FUNCTIONS REQUEST is answered before anything from the host is relayed, so x3270-family clients do not lose the first screen (the problem of gap 4). `ClientLink.accept()` does this for both the OSA-ICC and the local 3270 server, with gap 4's fix: this branch carries that commit, so the S/370 pull request should be merged after gap 4's.
- **Terminal type.** The client's terminal type goes to Hercules, which would take a device number from an `@` suffix in it. Only a plain `IBM-...` type is accepted (`ClientLink.negotiate()`, in gap 4's pull request), so a client reaches the device its LU name names and no other.
- **Exposure.** The port has no logon of its own, and the devices are often the operating system's master console. With a port number alone the SE listens on every address, as its own port does by default; `address:port` limits it. The README's security notes say so.
- **Messages.** SE0086I when the SE starts serving the devices, and when a client connects, leaves or is refused; SE0087W when it cannot listen, or leaves a device out.
- **Code.** A new module, `hmcse/local3270.py`, using the OSA-ICC module's TN3270 server side (`ClientLink`) and Hercules connection (`HerculesLeg`); started and stopped with the image in `hmcse/se_server.py`; the two fields in `web/app.js`.

Left for later: client IP filters, keeping the device connected when the client leaves (as Defer Host Disconnect does for OSA-ICC), LU names other than the device number, a view of who is connected, and the HMC Integrated 3270 Console for S/370 images.

## Gap 4: OSA-ICC sends its logo before TN3270E negotiation ends

The emulated OSA-ICC writes its logo screen before the TN3270E FUNCTIONS negotiation is complete. s3270 4.x discards it with *EOR received when not in 3270 mode, ignored*. The logo carried the only keyboard-restore, so the keyboard stays locked: s3270's `Connect()` never returned, and an x3270 or c3270 user would see a blank, locked screen. This is not specific to S/370; it affects every OSA-ICC session from an x3270-family client.

The s3270 trace shows the order:

```
RCVD SB TN3270E DEVICE-TYPE IS IBM-3278-2-E CONNECT 04S001 SE
SENT SB TN3270E FUNCTIONS REQUEST BIND-IMAGE RESPONSES SYSREQ CONTENTION-RESOLUTION SE
< 0000000000 F5C211 ... (logo: MVSTSO 172.24.0.4:3270 ... 03E5DE 2818-M05 03E5DE MVSCE) FFEF
Error: EOR received when not in 3270 mode, ignored
RCVD SB TN3270E FUNCTIONS IS (none) SE
tn3270 Now operating in connected-tn3270e mode.
```

[RFC 2355](https://www.rfc-editor.org/rfc/rfc2355) has the session start only once the FUNCTIONS negotiation has finished. The server should therefore answer FUNCTIONS before sending the first data record.

**Workaround.** Connect in plain TN3270 mode, for example `N:localhost:3270` in x3270, c3270 or s3270. The logo then arrives correctly. Press Clear before Enter: Enter on the unformatted logo screen sends the logo text to VTAM, which TSO rejected as logon input (IKJ56712I INVALID KEYWORD).

**Suggested fix.** In the OSA-ICC session start-up in `hmcse/osc.py`, send `FUNCTIONS IS` in reply to the client's `FUNCTIONS REQUEST` before writing the logo. Or hold the logo until negotiation is done, including a client that never sends FUNCTIONS. The same order should be checked in `osc3215.py` and the HMC's TN3270 client paths.

**Fix (branch `osa-icc-tn3270e-functions`).** `ClientLink.accept()` in `hmcse/osc.py` now sends DEVICE-TYPE IS and then waits for the client's FUNCTIONS REQUEST, which it answers with FUNCTIONS IS, before it returns. So the logo, a screen replayed after Defer Host Disconnect, and host data all follow the negotiation. A client that sends no FUNCTIONS REQUEST gets the session after 2 seconds, and plain TN3270 clients are unchanged. `osc3215.py` and the HMC's 3270 emulator are not affected: the 3215 card is line mode with every option refused, and the HMC's emulator connects as a plain TN3270 client.

Tested with s3270 4.x against an OSA-ICC session of an ESA/390 image with no operating system loaded, so the logo is the screen. On `dev`, `Connect()` did not return within 20 s, and the trace shows *EOR received when not in 3270 mode, ignored*. With the fix, it returns at once in TN3270E mode with the keyboard unlocked and the logo on the screen. Unit tests: `tests/test_osc_functions.py`.

**Terminal type (found in review).** The card passed the client's terminal type to Hercules with the session's device number after it (`IBM-3278-2-E@0400`). Hercules takes the device from what follows the first `@` and reads the type as a C string, so a type with an `@` and a NUL in it (`IBM-3278-2@0403` and a NUL) connected the client to that device instead: any free 3270 of the image, the integrated 3270 console's SYSG device included. This was so on `dev` before this work, and gap 3's local 3270 server shared it. `ClientLink.negotiate()` now accepts only a plain `IBM-...` type; a TN3270E client with another gets DEVICE-TYPE REJECT (INV-DEVICE-TYPE). The fix is the second commit of gap 4's pull request. Tested against Hercules on an OSA-ICC session and on the local 3270 port: such clients were connected to another 3270 and to a SYSG device before, and are refused now; s3270 still connects in both modes.

**Merging it with this branch.** This branch carries both commits of gap 4's pull request, and gap 3's local 3270 server relies on them: it calls the same `ClientLink.negotiate()` and `accept()` and has no FUNCTIONS exchange of its own. So gap 4's pull request should be merged first; git then skips the two copies when this branch is rebased onto `dev`. A local 3270 server with an exchange of its own (as gap 3 had before) would start every session 2 seconds late, waiting for a second FUNCTIONS REQUEST that never comes; `tests/test_local3270.py` checks that the first screen follows FUNCTIONS at once.

## Found in testing: Hercules output lines longer than 64 KiB

While testing gap 3, Deactivate sometimes hung for good with the image's 3270 connected. The cause was neither the new code nor S/370. The SE reads Hercules' log (stdout) and status (stderr) with `StreamReader.readline()`, which raises `ValueError` for a line longer than 64 KiB. The reader then stopped, silently. Once Hercules had written enough more, the pipe was no longer read, so Hercules' exit was never seen. CPython from 3.11.2 (gh-100133, merged in December 2022) makes asyncio's `Process.wait()` also wait for the pipes to close. That was changed back in July 2026 (gh-119710), for 3.13, 3.14 and 3.15 only. The Python 3.14.4 of these tests is from before that fix, so Deactivate waited for ever.

The Hercules used to test the fixes is built from SDL Hyperion `develop` at commit `ad45f430` (1 April 2026). `develop` builds from commit `ab094dc4` (25 January 2026) until the fix in `126ece58` (20 April 2026) stringize the external GUI messages on Linux (`EXTGUIMSG`), so the status stream is C source text with no line ends. The status reader died about 90 seconds after activation every time, and the SE showed no processor status. `master` was never affected.

The fix (commit "Keep reading Hercules' output past a line longer than 64 KiB") skips such lines, and both readers go on to the end of the stream. A second commit of that pull request skips such a line whole, however late its line end comes, and reports it in Hardware Messages as SE0088W, once for each stream in an activation; the number leaves SE0085W to SE0087W to this branch. This branch's copy is the first commit only. With the same Hercules build, both readers now reach end of file at Deactivate, which takes 2.4 s. The README warns against those builds.

## Minor items

As found in HERC-SE 1.2.0. The 2314 volumes, the start-up messages and the partition mode have since been dealt with (items 5, 6 and 7 of the Progress table).

- **Statements refused in profiles.** HERC-SE refuses `REXX`, `INCLUDE`, `SH`, `EXEC` and `SCRIPT` in profiles, a deliberate security choice. MVS/CE's `REXX MSGP ON` and `INCLUDE conf/local/custom.cnf` therefore cannot be carried over, and its shutdown script (`SCRIPTS/SHUTDOWN.RC`) cannot run. Its steps would need to become Automatic Operator rules or scheduled commands. `SHCMDOPT` was left out of the test for the same reason.
- **2314 volumes in the Media Library.** The library classifies DASD by file extension and does not list `.2314` (nor `.2311`, `.2305`, `.3340` or `.3375`) as DASD, although `DASD_TYPES` knows those device types. The files work when named by path in a device statement.
- **Hercules start-up messages.** After Activate, Hardware Messages showed only SE0001I and SE0002I. Hercules' configuration messages (for example a refused statement, HHC01441E) did not appear there, which makes a bad 370 device statement harder to diagnose.
- **Partition mode.** The image profile has no S/370 mode. *ESA/390* with plain CPs worked, but the processor-type page offers zIIPs and zAAPs that mean nothing on a 370.
- **z-era features that do not apply to 370 guests:** processor types, Logical Processor Add, SCLP-based Load from Removable Media and Change Removable Media, the integrated 3270 and ASCII consoles, OSA-Express QDIO and LCS networking, and the HMC Web Services API's z-specific objects. They do no harm, but the task lists would be clearer if they were hidden for S/370 images.

## Suggested changes and untested areas

The changes as first proposed, in priority order. All seven are done (see Progress, which names the files as built).

| Priority | Change | Files |
| --- | --- | --- |
| 1 | Write `LPARNUM BASIC` for S/370 images; optional *Basic mode* for ESA/390 | `hmcse/hercules.py` (`build_config`) |
| 2 | *Operating system console* setting: SCLP or integrated 3215-C/1052-C; send `/text` from Operating System Messages and Automatic Operator replies | `hmcse/hercules.py` (`os_command`), `hmcse/hao.py`, `hmcse/se_server.py`, `web/app.js` |
| 3 | *Local 3270 devices* on the profile's I/O page, served by a TN3270 listener on any channel | `hmcse/osc.py`, `hmcse/se_server.py`, `web/app.js` |
| 4 | Finish TN3270E FUNCTIONS negotiation before sending the logo | `hmcse/osc.py` (also check `osc3215.py`, the HMC TN3270 client) |
| 5 | List `.2314`, `.2311`, `.2305`, `.3340` and `.3375` files as DASD in the Media Library | `hmcse/media.py` |
| 6 | Show Hercules configuration errors (HHC01441E and similar) in Hardware Messages | `hmcse/hercules.py` |
| 7 | An S/370 partition mode, and z-only tasks hidden for S/370 images | `hmcse/processors.py`, `web/app.js` |

**Not tested yet:**

- VM/370 and DOS/VS guests.
- Tape mounts (3420 at 100-103 and 310-313).
- Shadow-file checkpoint and back-out on 3350 volumes.
- CTC connections and Shared I/O between two MVS images, for example JES2 NJE or VTAM over CTC.
- IOCP Mode with an S/370 image, including the gap 3 workaround, and local 3270 devices in IOCP Mode.
- Local 3287 printers (TN3270E printer sessions) and an HMC 3270 emulator session on the local 3270 port (unit tested only).
- Logon through the HMC's Single Object Operations.
