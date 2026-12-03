# References

The console follows IBM's published documentation for the tasks it recreates. The
documents are not copied into this repository; these are their public locations.

## OSA Advanced Facilities and OSA/SF

* *Open Systems Adapter/Support Facility on the Hardware Management Console*,
  SC14-7580-02 (z/OS 2.2 library, HMC 2.13.0):
  <https://www.ibm.com/docs/en/SSLTBW_2.2.0/pdf/ioa2sf20.pdf>.
  Chapter 2 (the Advanced Facilities and card specific windows, panel and manual
  configuration, Activate configuration, Display OAT entries), chapter 3 (the
  configuration source file format) and chapter 4 (the validation messages and
  their codes).
* The same book, first edition, SC14-7580-00 (z/OS 2.1 library):
  <https://www.ibm.com/docs/en/SSLTBW_2.1.0/pdf/ioa2sf00.pdf>.
* *OSA-Express Implementation Guide*, SG24-5948 (IBM Redbooks), appendix C
  (OSA/SF on the HMC: Card Trace/Log/Dump Facilities, Enable Disable Port,
  Query Port Status, View Port Parameters):
  <https://www.redbooks.ibm.com/redbooks/pdfs/sg245948.pdf>.

The *Hardware Management Console Operations Guide* for HMC 2.13.0 is published only
as the HMC's online help, not as a PDF; there the task is OSA Advanced Facilities in
the Operational Customization task group, for a CPC.

## The Hardware Management Console

* *System z Hardware Management Console Operations Guide*, Version 2.12.0,
  SC28-6919-00a: <https://www.ibm.com/support/pages/sites/default/files/inline-files/SC28-6919-00a.pdf>.
  Configure 3270 Emulators (chapter 5), Integrated 3270 Console and Integrated
  ASCII Console (chapter 6), and the tasks and default user IDs (appendix A).

## OSA-ICC (OSC channels)

* *OSA-Express3 Integrated Console Controller Dual-Port User's Guide*,
  SA23-2266-02 (February 2013, zEC12, HMC 2.13):
  <https://www.ibm.com/docs/en/SSLTBW_2.1.0/pdf/ioa2dp20.pdf>. Chapter 2 (the
  connection rules for LU names and client IP addresses), chapter 4 (the Advanced
  Facilities windows: client connections, sessions and server configuration,
  panel and manual configuration, activate, debug utilities), chapter 5 (the
  source file), chapter 6 (the logo) and chapter 7 (the validation codes).
* The earlier *OSA-Express Integrated Console Controller User's Guide*,
  SA22-7990-01: <https://www.ibm.com/docs/en/SSLTBW_2.1.0/pdf/ioa2m120.pdf>.
* The later *OSA-ICC User's Guide*, SC27-9003-02:
  <https://www.ibm.com/docs/en/module_1678991624569/pdf/SC27-9003-02.pdf>.
* *OSA-Express Integrated Console Controller Implementation Guide*, SG24-6364
  (IBM Redbooks): <https://www.redbooks.ibm.com/redbooks/pdfs/sg246364.pdf>.
* *Open Systems Adapter-Express Integrated Console Controller 3215 Support*,
  SA23-2247-00 (January 2009): <https://www.ibm.com/docs/en/SSLTBW_2.1.0/pdf/ioa2sp00.pdf>.
  The 3215 mode (CHPARM=40) for the z/TPF master console: the Advanced
  Facilities windows (figures 6-14), the source file tags, the validation codes
  and the OSAC client messages.
* TN3270E: RFC 2355.

## Hercules

* 3270/3287 device statements and terminal types (`IBM-3278-2@devnum`), QETH (OSD) and LCS (OSE) device statements and the LCS OAT file format: the
  Hercules documentation, <https://sdl-hercules-390.github.io/html/>.
