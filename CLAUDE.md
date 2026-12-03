# Working in this repository

## Branches
- `main` is the released branch. Do not push to it directly.
- `dev` is the working branch. Commit and push changes to `dev`
  (`git push -u origin dev`).
- To release work, open a pull request from `dev` into `main`, and leave the merge
  to the repository owner unless they ask you to merge it.

## Project layout
- `hmcse/se_server.py`: Support Element. Runs on the Hercules server and owns one CPC;
  each image is its own Hercules process.
- `hmcse/hmc_server.py`: Hardware Management Console. Manages several SEs through each
  SE's API token.
- `hmcse/hercules.py`: controls one Hercules process (EXTERNALGUI mode: commands on
  stdin, log on stdout, status on stderr).
- `hmcse/common.py`: users, logon sessions, roles, event hub, shared by both servers.
- `web/`: the browser interface, shared by SE and HMC (`app.js`, `wm.js` window
  manager, `icons.js`, `os2.css`).

## Conventions
- Icons are original drawings. Do not add IBM artwork; users can put their own images
  in `web/icons/custom/` (git-ignored).
- The HMC shows no watermark background; only the SE does.
