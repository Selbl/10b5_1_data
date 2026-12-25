# Making a release

Releases are quarterly, named `vYYYY.MM` after the month they are built in (`vYYYY.MM.N` for a
fix). The Mac's quarterly job (docs/automation.md) does step 1 and stops there: the dataset waits in
`dist/releases/` of the scheduled clone (`~/10b5_1_automation`), and everything from step 2 on is
yours. A published release never changes.

## One-time setup

1. **Pages:** repository Settings > Pages > Source: *GitHub Actions*.
2. **Zenodo:** create a personal access token at zenodo.org (Applications >
   Personal access tokens, scopes `deposit:write` and `deposit:actions`) and keep it
   in your shell as `ZENODO_TOKEN`. Try the steps below once with `--sandbox` and a
   sandbox.zenodo.org token. Do **not** turn on Zenodo's GitHub integration for this
   repository: it archives only the source code, and would create a second record.

## Each release

```bash
# 1. Build and check. Fails, and writes nothing, if validation fails.
10b5 release build --version v2026.12 --scoreboard dist/validation/scoreboard.md
less dist/releases/v2026.12/RELEASE_NOTES.md

# 2. Upload to Zenodo as a draft. First release: omit --previous.
#    Later releases: --previous <deposition id of the last version>.
10b5 release zenodo dist/releases/v2026.12 --previous 1234567
#    Prints the draft link and its reserved DOI. Review the draft on zenodo.org.
#    Built a newer version before publishing, or the upload stopped? --draft <deposition id>
#    sends only the files that differ, updates the details and keeps the DOI.

# 3. Tag the code and create the GitHub release with the files and the DOI line.
git tag v2026.12 && git push origin v2026.12
{ echo "Zenodo DOI: 10.5281/zenodo.NNNNNNN"; echo; cat dist/releases/v2026.12/RELEASE_NOTES.md; } > /tmp/notes.md
gh release create v2026.12 dist/releases/v2026.12/* --title "Release v2026.12" --notes-file /tmp/notes.md

# 4. Publish the Zenodo draft on zenodo.org (this makes the DOI permanent).
```

Publishing the GitHub release triggers the Pages workflow, which downloads the
release files and redeploys the browse site with the new data and DOI.

After a release, update the version and its DOI in the README ("How to cite") and in `CITATION.cff`
(`identifiers`). The concept DOI, 10.5281/zenodo.25606293, covers all versions and never changes. The
deposition id of v2026.12.11, for the next `--previous`, is 25606294.

## Fixes

To upload less when only some tables changed, add `--like dist/releases/<last version>` to `release build`. A table with the same
rows then keeps the earlier Parquet file byte for byte.

Never replace files in a published release. Build `vYYYY.MM.1` with the fix and
publish it as a new Zenodo version; its release notes should say what changed.
