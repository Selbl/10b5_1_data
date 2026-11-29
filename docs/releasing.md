# Making a release

Releases are monthly, named `vYYYY.MM` (`vYYYY.MM.N` for a fix). They are built on
the machine that holds the finished warehouse (normally the Mac that drains the LLM
queue), then published to GitHub and Zenodo. A published release never changes.

## One-time setup

1. **Pages:** repository Settings > Pages > Source: *GitHub Actions*.
2. **Zenodo:** create a personal access token at zenodo.org (Applications >
   Personal access tokens, scopes `deposit:write` and `deposit:actions`) and keep it
   in your shell as `ZENODO_TOKEN`. Try the steps below once with `--sandbox` and a
   sandbox.zenodo.org token. Do **not** turn on Zenodo's GitHub integration for this
   repository: it archives only the source code, and would create a second record.
3. Fill in the `TODO` author fields in `CITATION.cff` and `zenodo.json`.

## Each release

```bash
# 1. Build and check. Fails, and writes nothing, if validation fails.
10b5 release build --version v2026.12 --scoreboard dist/validation/scoreboard.md
less dist/releases/v2026.12/RELEASE_NOTES.md

# 2. Upload to Zenodo as a draft. First release: omit --previous.
#    Later releases: --previous <deposition id of the last version>.
10b5 release zenodo dist/releases/v2026.12 --previous 1234567
#    Prints the draft link and its reserved DOI. Review the draft on zenodo.org.

# 3. Tag the code and create the GitHub release with the files and the DOI line.
git tag v2026.12 && git push origin v2026.12
{ echo "Zenodo DOI: 10.5281/zenodo.NNNNNNN"; echo; cat dist/releases/v2026.12/RELEASE_NOTES.md; } > /tmp/notes.md
gh release create v2026.12 dist/releases/v2026.12/* --title "Release v2026.12" --notes-file /tmp/notes.md

# 4. Publish the Zenodo draft on zenodo.org (this makes the DOI permanent).
```

Publishing the GitHub release triggers the Pages workflow, which downloads the
release files and redeploys the browse site with the new data and DOI.

After the first release, add the concept DOI to `CITATION.cff` (`identifiers`)
and the README badge.

## Fixes

Never replace files in a published release. Build `vYYYY.MM.1` with the fix and
publish it as a new Zenodo version; its release notes should say what changed.
