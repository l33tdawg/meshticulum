# Beta.1 publication handoff

This is the exact final publication sequence. Do not execute it until physical
acceptance and owner approval are recorded.

## Required evidence

- Clean source commit and matching local/remote branch.
- Successful release-candidate workflow or local
  `tools/build_release.py --output <new-directory>`.
- `RELEASE_MANIFEST.json` showing `publication_authorized: false`,
  `physical_acceptance: false` before approval, then an external signed
  go/no-go record after review.
- Heltec/Heltec and HAT/Heltec `acceptance.json` receipts from
  `tools/verify_transport_acceptance.py`.
- Loss/retry, expired and revoked hardware controls.
- Installed-wheel check on the exact artifact.

## Tag

The intended tag is:

```text
v1.0.0-beta.1
```

The tag must point to the exact clean source commit used by the release
manifest. Do not tag a generated docs-only head, a dirty tree or a commit whose
wheel has not been rebuilt and rechecked.

With the owner-approved signing key:

```sh
git tag -s v1.0.0-beta.1 "$BETA_SOURCE_COMMIT" -m "Meshticulum 1.0.0-beta.1"
git show --no-patch --show-signature v1.0.0-beta.1
git push origin v1.0.0-beta.1
```

Do not move or force-update the tag after publication.

## Draft release

Create a draft prerelease first:

```sh
gh release create v1.0.0-beta.1 \
  path/to/meshticulum-1.0.0b1-py3-none-any.whl \
  path/to/meshticulum-1.0.0b1.tar.gz \
  path/to/RELEASE_MANIFEST.json \
  path/to/SHA256SUMS \
  --title "Meshticulum 1.0.0-beta.1" \
  --notes-file docs/BETA1_RELEASE_NOTES.md \
  --prerelease \
  --draft
```

Then, independently:

1. Download every draft asset through a fresh session.
2. Verify each file against `SHA256SUMS`.
3. Verify the installed wheel version and public imports.
4. Confirm the release body and asset names contain no alpha.5 runtime claim.
5. Confirm the source archive contains firmware source/build inputs and the
   transport docs/examples.
6. Obtain explicit owner approval for the exact draft URL.
7. Publish without replacing assets.

## After publication

- Verify the anonymous release endpoint and every asset.
- Record the published tag/commit, asset hashes, acceptance receipts and
  approval message.
- Update the project site with the exact published links and limitations.
- Leave earlier alpha tags and assets unchanged.
- Notify downstream Lantern owners with the exact Meshticulum tag and hashes.
