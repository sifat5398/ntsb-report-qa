# Publish the file with the reports (owner, once)

`make load-reports` downloads one file from a GitHub Release. Until you publish it, the guide in the README stops at that step. You need no key and no payment.

1. **Push first**, and wait until CI is green. The release should point to a commit that has `data/corpus/dataset.json`.
2. **Find the file** on your computer: `data/deploy/ntsb-reports-v1.tar.xz`, about 2.9 MB. In Terminal, this opens its folder in Finder:
   ```bash
   open data/deploy
   ```
   Check that it is the right file. Both commands must show the same long number:
   ```bash
   shasum -a 256 data/deploy/ntsb-reports-v1.tar.xz
   grep sha256 data/corpus/dataset.json
   ```
3. Open the repo on GitHub. On the right side, click **Releases**, then **Draft a new release** (or **Create a new release**).
4. Click the tag field, type exactly `reports-v1`, and choose **Create new tag: reports-v1 on publish**. Target: `main`.
5. **Title:** `Reports for local use, v1`
6. **Description:** copy this:
   > Text and search vectors of 24 NTSB aviation accident reports, for `make load-reports`. Extracted text in pieces, no photos, not the complete reports. Courtesy: National Transportation Safety Board. The NTSB does not endorse this project. Details are in NOTICE.txt inside the file.
7. Drag **only** `ntsb-reports-v1.tar.xz` into the box for binary files, and wait until the upload is finished. Do not rename it. Do not upload the other files of the folder.
8. Click **Publish release**.
9. **Test it like a visitor:**
   ```bash
   curl -L -o /tmp/reports-test.tar.xz https://github.com/sifat5398/ntsb-report-qa/releases/download/reports-v1/ntsb-reports-v1.tar.xz
   shasum -a 256 /tmp/reports-test.tar.xz
   ```
   The number must be the same as in step 2.

**If you made a mistake:** a wrong file can do no harm, because the command refuses it. Edit the release, delete the wrong file, and upload the right one.
