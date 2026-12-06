# HERC-SE: Gaps in System/370 Support

## Summary

MVS/CE v4.1.0 (MVS 3.8j) runs as an S/370 image under HERC-SE 1.2.0 with one profile workaround. IPL, TSO logon through the emulated OSA-ICC, operator commands and a card-reader job all worked. Four gaps stop HERC-SE from being a natural console for 370-era systems; each is a small, contained change.

| # | Gap | Effect on a 370 guest | Workaround today | Where a fix belongs |
| --- | --- | --- | --- | --- |
| 1 | HERC-SE always runs Hercules in LPAR mode (`LPARNUM nn`) | MVS 3.8j stops in disabled wait 064, reason 005, during NIP | Add `LPARNUM BASIC` to the profile's extra statements | `hmcse/hercules.py`, `build_config()` |
| 2 | Operating System Messages sends SCLP commands | MVS commands are refused; only System Programmers can issue them | Hercules Command task with a `/` prefix | `hmcse/hercules.py` `os_command()`, `web/app.js` |
| 3 | Only channels holding nothing but 3270/3287 devices become reachable consoles | The master console at 010 (on channel 0 with unit-record devices) cannot be reached | Run MVS on its 3215 alternate console at 009 | `hmcse/osc.py` `osc_mode()`, image profile I/O page |
| 4 | OSA-ICC sends its logo before TN3270E negotiation finishes | x3270-family clients discard the screen and the keyboard stays locked | Connect in plain TN3270 mode (`N:host:port`) | `hmcse/osc.py` session start-up |

The tests ran in a throwaway container setup against HERC-SE 1.2.0, with no changes to the code. The fixes are being made in a fork, on the `s370-support` branch; the table below tracks them. Every change is gated on the S/370 architecture mode or is off by default, so ESA/390 and z/Architecture images behave as before.

## Progress

| Item | Change | Status |
| --- | --- | --- |
| Gap 1 | `LPARNUM BASIC` for S/370 images | Done. MVS/CE v2.1.2 IPLed under Hercules 4.10 from the generated configuration: TSO started (IKT005I); the old `LPARNUM 02` header still gives wait 064 reason 005. ESA/390 and z/Arch keep their partition number. Not yet re-run through an SE. |
| Gap 2 | Operating system console setting: SCLP or integrated 3215-C/1052-C | Done. Through an SE running MVS/CE v2.1.2: an Operator's command was answered, an anchored Automatic Operator reply rule fired, nothing reached SCLP; an ESA/390 image still uses SCLP. |
| Gap 3 | Local 3270 devices served by a TN3270 listener | Not started |
| Gap 4 | TN3270E FUNCTIONS before the logo | Not started; separate pull request (affects every OSA-ICC session, not only S/370) |
| Item 5 | Media Library DASD extensions | Done. The extensions now follow `DASD_TYPES`, so the FBA types (`.3370`, `.9336` ...) are covered too. MVS/CE's `sortw1.2314` is listed as DASD by an SE. |
| Item 6 | Hercules configuration errors in Hardware Messages | Done. Cause: the `devlist 0000` query the SE runs right after starting Hercules read its whole start-up output, errors included, and kept it out of the log. Its errors (severity E and S) are now hardware messages; information and routine warnings stay out. Through an SE: a bad statement gave HHC01441E, a missing volume HHC00401E and HHC01463E. |
| Item 7 | S/370 partition mode; z-only tasks for S/370 images | Done. An S/370 mode (CPs only) linked to the S/370 architecture mode both ways. Change Removable Media and Integrated 3270 Console are greyed for S/370 images, as tasks that do not apply are; Load from Removable Media stays (its `.ins` load works in S/370 mode, tested) without the SCLP "assign" choice. Integrated ASCII Console stays: its 3215 stand-in may serve an S/370 guest (not tested). Checked through an SE and in a headless browser. |

## Test setup

The test used HERC-SE's own container setup from the `docker` branch: two Support Elements and one HMC, with Hercules built from SDL Hyperion `master` with HERC-SE's five patches. It ran under Docker Desktop on an Apple silicon Mac (arm64).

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
- Automatic Operator *reply* and *priority* rules are entered on the console. Hercules matches the logged line, prefix included, so the SE adds the prefix to each `^` anchor (`^IEA101A` becomes `^/ *IEA101A`): a rule is written against the messages as the window shows them. The rule editor's *Test* now ignores leading blanks, as Hercules does.
- Tests: `tests/test_os_console.py`, `tests/test_image_os_console.py` and `tests/test_hao.py`, which include guards for the SCLP behaviour. Through an SE running MVS/CE v2.1.2 (S/370, the console left on Automatic): OPERATOR's `D T`, sent with *Priority* ticked, was answered with IEE136I; the anchored rule `^IKT005I TCAS IS INITIALIZED` replied `D A,L` and MVS answered with IEE102I; nothing reached SCLP. An ESA/390 image with a 3215-C still sent its commands to SCLP.

## Gap 3: the 3270 master console at 010 cannot be reached

MVS/CE's master console, the 3270 at 010, has no way in from outside the SE. HERC-SE gives clients a 3270 only through an OSC (OSA-ICC) channel: `osc_mode()` treats a channel path as OSC only when every device on it is a 3270 or 3287. Hercules places 0010 on channel path 00, together with the 3215-C at 009, readers at 00C, 01A and 01C, punches at 00D and 01D, and printers at 00E, 00F and 015. So channel 00 is not an OSC channel. Hercules' own console port, which would serve 0010 directly, listens only on 127.0.0.1 inside the SE.

This layout is normal for a 370. Local consoles and unit-record devices shared channel 0, and the console address is fixed in the MVS, VM or DOS sysgen, so it cannot simply be renumbered.

The HMC's Integrated 3270 Console does not help either. It uses a SYSG device, which needs operating system support that 370-era systems lack.

In the test, MVS carried on using the 3215-C at 009 as its console, so the system was usable through gap 2's workaround. A real 370 operator would expect the 3270 master console, with its full-screen display and PF keys.

**Possible workaround (untested).** In IOCP Mode, the IOCDS decides each device's channel path. An IOCDS could put 0010 alone on a `TYPE=OSC` path, and give it an OSA-ICC session.

**Suggested fix.** Add a *local 3270 devices* list to the image profile's I/O page, by device number, like the existing *OSA-ICC 3215 channels* field. The SE would serve those devices from a TN3270 listener on any channel, with LU names and client IP filters as OSA-ICC sessions have. For 370 images this stands in for a local 3274 control unit, the authentic attachment for that era, rather than OSA-ICC, which 370s never had.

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

## Minor items

- **Statements refused in profiles.** HERC-SE refuses `REXX`, `INCLUDE`, `SH`, `EXEC` and `SCRIPT` in profiles, a deliberate security choice. MVS/CE's `REXX MSGP ON` and `INCLUDE conf/local/custom.cnf` therefore cannot be carried over, and its shutdown script (`SCRIPTS/SHUTDOWN.RC`) cannot run. Its steps would need to become Automatic Operator rules or scheduled commands. `SHCMDOPT` was left out of the test for the same reason.
- **2314 volumes in the Media Library.** The library classifies DASD by file extension and does not list `.2314` (nor `.2311`, `.2305`, `.3340` or `.3375`) as DASD, although `DASD_TYPES` knows those device types. The files work when named by path in a device statement.
- **Hercules start-up messages.** After Activate, Hardware Messages showed only SE0001I and SE0002I. Hercules' configuration messages (for example a refused statement, HHC01441E) did not appear there, which makes a bad 370 device statement harder to diagnose.
- **Partition mode.** The image profile has no S/370 mode. *ESA/390* with plain CPs worked, but the processor-type page offers zIIPs and zAAPs that mean nothing on a 370.
- **z-era features that do not apply to 370 guests:** processor types, Logical Processor Add, SCLP-based Load from Removable Media and Change Removable Media, the integrated 3270 and ASCII consoles, OSA-Express QDIO and LCS networking, and the HMC Web Services API's z-specific objects. They do no harm, but the task lists would be clearer if they were hidden for S/370 images.

## Suggested changes and untested areas

The changes, in priority order. Each is small and local to the files named.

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
- IOCP Mode with an S/370 image, including the gap 3 workaround.
- Logon through the HMC's Single Object Operations.
