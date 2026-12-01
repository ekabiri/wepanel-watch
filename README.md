# WePanel paper watch

Every Sunday this finds papers posted in the past 8 days that match your WePanel subjects. It uses no AI and costs nothing.

**Where it looks**
- **arXiv**, through its free search API.
- **bioRxiv**, through its free API. Only for subjects that already have a bioRxiv paper.
- **The journals your papers came from**, through Crossref, a free index of every publisher's DOIs. `sources.json` lists one DOI from each journal, and the script looks up that journal and checks what it published this week. Right now that covers Nature, Nature Communications, Nature Nanotechnology, Scientific Reports, Science, Science Advances, Advanced Optical Materials, IEEE TCAD, J. Micro/Nanopatterning, Optica, ACS Applied Polymer Materials, Micromachines, Opto-Electronic Advances, Light: Advanced Manufacturing and J. Photopolymer Science and Technology.

**What it writes:** `candidates.json`. For each subject, this is the best-matching new papers (up to 10), each with its title, authors, date, arXiv ID or DOI and abstract. The Claude task reads this one file instead of searching the web.

## Setup (about 10 minutes, once)

1. Sign in at github.com (a free account is enough). Click **New repository**, name it `wepanel-watch`, choose **Public**, tick **Add a README file**, then click **Create repository**.
   Public matters for two reasons: scheduled runs are free in public repositories, and Claude can read the list without a password. The list only contains public paper titles and abstracts.
2. Click **Add file → Upload files** and drag in `watch.py` and `sources.json`. Click **Commit changes**.
3. Click **Add file → Create new file**. For the name, type `.github/workflows/watch.yml`. Paste in the contents of `watch.yml` and click **Commit changes**.
4. Optional: Crossref asks callers to leave an email. Go to **Settings → Secrets and variables → Actions → Variables → New repository variable**, use the name `CONTACT_EMAIL`, and set the value to your email.
5. Test it now: open the **Actions** tab, click **WePanel paper watch**, click **Run workflow**, and wait about a minute. A green tick means it worked, and `candidates.json` appears in the repository.
6. Send Claude the repository link so the weekly Claude task can be switched to read the list.

## Changing what it looks for

Edit `sources.json` on GitHub (open the file and click the pencil icon):
- `families`: the keyword rules for each approach. A paper matches an approach when its title or abstract contains one of the `terms`, and also one of the `require` words if that approach lists any.
- `seed_dois`: add a DOI from a new journal so the script starts checking that journal.
- `known`: arXiv IDs and DOIs already in the subject, so they are never suggested again. This is a convenience only; Claude also checks for duplicates against WePanel.
- New subject: copy an existing block and change it. Until a subject is in this file, the Claude task searches the web for it as before.
