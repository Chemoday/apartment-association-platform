#!/usr/bin/env bash
# Build the files of a release (docs/DEPLOYMENT.md "Versions and releases"):
#
#   build-release.sh <vX.Y.Z> <commit> <output dir>
#
# Run by .github/workflows/release.yml from a checkout of the repository. Takes the commit's
# deploy/ and install/ with git archive (only committed files), bakes the version into
# install/install.sh and writes into the output directory:
#   install.sh           the installer of this version
#   aap-release.tar.gz   aap-<version>/ with deploy/, install/, VERSION (VERSION=, COMMIT=) and
#                        release.json
#   release.json         the contract of the release (docs/CONTRACT.md); IMAGE_REF and
#                        IMAGE_DIGEST in the environment fill its image
#   SHA256SUMS           of the three files above
set -euo pipefail
umask 022  # the modes in the archive never depend on the runner

die() { printf 'build-release: %s\n' "$*" >&2; exit 1; }

if [[ $# -ne 3 ]]; then
    echo "usage: build-release.sh <vX.Y.Z> <full commit id> <output dir>" >&2
    exit 2
fi
VERSION=$1
COMMIT=$2
OUT=$3
[[ "$VERSION" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || die "the version must look like v1.2.3, not $VERSION"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "the commit must be a full 40-character commit id"
git cat-file -e "$COMMIT^{commit}" 2> /dev/null || die "no commit $COMMIT in this repository"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
top="aap-$VERSION"
# The files of the project's own VPS (deploy/hosts/, HOST_CHANGELOG.md) are no part of an install.
git archive --format=tar --prefix="$top/" "$COMMIT" deploy install \
    ':(exclude)deploy/hosts' ':(exclude)deploy/HOST_CHANGELOG.md' | tar -x --no-same-permissions -C "$work"

installer="$work/$top/install/install.sh"
[[ -f "$installer" && -f "$work/$top/deploy/deploy.sh" ]] || die "the commit has no installer"
# Exactly one line is replaced; anything else means install.sh changed its form.
[[ $(grep -c '^RELEASE_VERSION=""$' "$installer") -eq 1 ]] \
    || die 'install/install.sh must hold exactly one line RELEASE_VERSION=""'
sed -i "s/^RELEASE_VERSION=\"\"\$/RELEASE_VERSION=\"$VERSION\"/" "$installer"
printf 'VERSION=%s\nCOMMIT=%s\n' "$VERSION" "$COMMIT" > "$work/$top/VERSION"

# release.json (epic E17 H8, docs/CONTRACT.md): what tooling may rely on. The image and its digest
# come from the release workflow (IMAGE_REF, IMAGE_DIGEST); the minimums are those install.sh
# checks; the migration head is the revision no other migration of the commit follows.
migration_head=""
if git cat-file -e "$COMMIT:alembic/versions" 2> /dev/null; then
    migration_head=$(git archive "$COMMIT" alembic/versions | python3 -c '
import ast, sys, tarfile
revisions, downs = set(), set()
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
    for member in archive:
        if not member.name.endswith(".py"):
            continue
        tree = ast.parse(archive.extractfile(member).read())
        for node in tree.body:
            target = getattr(node, "target", None) or (node.targets[0] if isinstance(
                node, ast.Assign) else None)
            if not isinstance(target, ast.Name) or target.id not in ("revision", "down_revision"):
                continue
            if getattr(node, "value", None) is None:
                continue
            value = ast.literal_eval(node.value)
            if target.id == "revision":
                revisions.add(value)
            elif target.id == "down_revision" and value:
                downs.update(value if isinstance(value, (tuple, list)) else [value])
heads = sorted(revisions - downs)
if len(heads) != 1:
    sys.exit("the migrations have %d heads: %s" % (len(heads), heads))
print(heads[0])
') || die "the migration head of $COMMIT is not exactly one"
fi
min_docker=$(sed -n 's/^MIN_DOCKER_MAJOR=//p' "$installer")
min_compose=$(sed -n 's/^MIN_COMPOSE_VERSION=//p' "$installer")
for minimum in "$min_docker" "$min_compose"; do
    [[ -z "$minimum" || "$minimum" =~ ^[0-9]+(\.[0-9]+)*$ ]] \
        || die "install.sh has a minimum that is no plain version: $minimum"
done
VERSION="$VERSION" COMMIT="$COMMIT" HEAD_REVISION="$migration_head" MIN_DOCKER="$min_docker" \
    MIN_COMPOSE="$min_compose" python3 -c '
import json, os
value = lambda name: os.environ.get(name) or None
print(json.dumps({
    "schema": 1,
    "version": os.environ["VERSION"],
    "commit": os.environ["COMMIT"],
    "image": {"ref": value("IMAGE_REF"), "digest": value("IMAGE_DIGEST")},
    "requires": {"docker_engine": value("MIN_DOCKER"), "compose": value("MIN_COMPOSE"),
                 "arch": ["amd64"]},
    "migrations": {"head": value("HEAD_REVISION")},
}, indent=2, sort_keys=True))
' > "$work/$top/release.json"

mkdir -p "$OUT"
install -m 755 "$installer" "$OUT/install.sh"
# Same content, same archive: sorted names, no local owners, the commit's time.
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$(git log -1 --format=%ct "$COMMIT")" \
    -czf "$OUT/aap-release.tar.gz" -C "$work" "$top"
install -m 644 "$work/$top/release.json" "$OUT/release.json"
(cd "$OUT" && sha256sum install.sh aap-release.tar.gz release.json > SHA256SUMS)
echo "built $VERSION ($COMMIT): $OUT/install.sh $OUT/aap-release.tar.gz $OUT/release.json $OUT/SHA256SUMS"
