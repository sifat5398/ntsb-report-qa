# Publish the file with the reports (owner, once)

**Done for v1:** [Reports data v1](https://github.com/sifat5398/ntsb-report-qa/releases/tag/reports-v1) is published since 2027-01-02, from commit `002a082`. Keep this guide for a later version.

`make load-reports` downloads one file from a GitHub Release. Without the release, the guide in the README stops at that step. You need no key and no payment.

1. **Push first**, and wait until CI is green. The release should point to a commit that has `data/corpus/dataset.json`.
2. **Make the file.** Git ignores it, so it is not there until you run this:
   ```bash
   make reports-pack
   make reports-check
   ```
   Go on **only** if the last line starts with `OK: upload this file`. Otherwise:

   | You see | Do this |
   |---|---|
   | `There is no dump yet` | `make db-up`, then `make deploy-dump`, then step 2 again |
   | `ntsb-reports-v1.tar.xz is missing` | `make reports-pack` did not run or failed. Run it again and read its message |
   | `dataset.json has changes that are not committed` | The new file differs from the published version. This also happens after every new `make deploy-dump`, because the dump holds its date. For v1, stop: `git checkout data/corpus/dataset.json`, and do not upload the file. A new version needs a new name (D-037) |
   | `the sha256 is different` | The file is not the one that the repo names. Run `make reports-pack` again |

   Then open its folder in Finder:
   ```bash
   open data/deploy
   ```
3. Open the repo on GitHub. On the right side, click **Releases**, then **Draft a new release** (or **Create a new release**).
4. Click the tag field, type exactly `reports-v1`, and choose **Create new tag: reports-v1 on publish**. Target: `main`.
5. **Title:** `Reports data v1`
6. **Description:** copy this:
   > Text and search vectors of 24 NTSB aviation accident reports, for `make load-reports`. Extracted text in pieces, no photos, not the complete reports. Courtesy: National Transportation Safety Board. The NTSB does not endorse this project. Details are in NOTICE.txt inside the file.
7. Drag **only** `ntsb-reports-v1.tar.xz` into the box for binary files, and wait until the upload is finished. Do not rename it. Do not upload the other files of the folder.
8. Click **Publish release**.
9. **Test it like a visitor:**
   ```bash
   curl -L -o /tmp/reports-test.tar.xz https://github.com/sifat5398/ntsb-report-qa/releases/download/reports-v1/ntsb-reports-v1.tar.xz
   shasum -a 256 /tmp/reports-test.tar.xz
   grep sha256 data/corpus/dataset.json
   ```
   Both numbers must be the same.

**If you made a mistake:** a wrong file can do no harm, because the command refuses it. Edit the release, delete the wrong file, and upload the right one.
