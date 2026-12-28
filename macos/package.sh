#!/bin/bash
# Build a native-architecture, ad-hoc signed disk image. Never install into the host.
set -euo pipefail
fail() { printf '%s\n' "$1" >&2; exit 1; }
[[ $(uname -s) == Darwin ]] || fail "Build the DMG on macOS."
[[ $# -le 1 ]] || fail "Usage: bash macos/package.sh [OUTPUT_DIRECTORY]"
cd "$(dirname "$0")/.."
arch=$(uname -m)
case "$arch" in
  arm64) cpu=aarch64; digest=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255 ;;
  x86_64) cpu=x86_64; digest=c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995 ;;
  *) fail "Unsupported Mac architecture: $arch" ;;
esac
out=${1:-dist}
mkdir -p "$out"
out=$(cd "$out" && pwd -P)
name="Research-Explorer-$arch.dmg"
[[ ! -e "$out/$name" && ! -L "$out/$name" ]] || fail "Move the existing $name first."
work=$(mktemp -d "${TMPDIR:-/tmp}/explorer.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
image="$work/image"
app="$image/Research Explorer.app"
resources="$app/Contents/Resources"
mkdir -p "$resources" "$image/Sources"
export MACOSX_DEPLOYMENT_TARGET=13.0

# Start from a relocatable interpreter, never a symlink back to a developer's virtualenv.
asset="cpython-3.12.16+20261215-$cpu-apple-darwin-install_only_stripped.tar.gz"
curl --fail --silent --show-error --location --retry 3 --proto '=https' \
  "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/$asset" \
  -o "$work/python.tar.gz"
echo "$digest  $work/python.tar.gz" | shasum -a 256 -c -
tar -xzf "$work/python.tar.gz" -C "$work"
python="$work/python/bin/python3.12"
uv export --frozen --no-dev --no-emit-project --output-file "$work/requirements.txt" >/dev/null
uv pip install --python "$python" --target "$work/wheels" --link-mode copy \
  --no-build --no-deps --require-hashes -r "$work/requirements.txt"

# Build just Git's local command dispatcher and builtins. Include corresponding source.
revision=03b41523c576f26ad34085378717a0c1b287470f # Git v2.56.1
git init -q "$work/git-src"
git -C "$work/git-src" fetch -q --depth=1 --no-tags https://github.com/git/git.git "$revision"
git -C "$work/git-src" checkout -q --detach "$revision"
git -C "$work/git-src" archive --prefix=git-2.56.1/ "$revision" | gzip > "$image/Sources/git-2.56.1.tar.gz"
cp macos/package.sh "$image/Sources/"
make -s -C "$work/git-src" -j4 git prefix=/usr CC=clang CFLAGS="-Os" \
  NO_RUST=1 NO_HOMEBREW=1 NO_FINK=1 NO_DARWIN_PORTS=1 NO_GETTEXT=1 \
  NO_CURL=1 NO_EXPAT=1 NO_OPENSSL=1 NO_TCLTK=1 NO_PERL=1 NO_PYTHON=1

"$python" -IB macos/prepare_runtime.py "$work" "$resources"
npm run build --prefix frontend -- --outDir "$resources/Web"
runtime="$resources/Runtime"
# Sign nested native code before sealing the outer bundle. Fail on build-host libraries.
while IFS= read -r -d '' file; do
  deps=$(otool -L "$file" | tail -n +2 | awk '{print $1}')
  if echo "$deps" | grep -Ev '^($|/usr/lib/|/System/Library/|@rpath/|@executable_path/|@loader_path/)'; then
    fail "Unexpected external dependency of $file"
  fi
  codesign --force --sign - "$file"
done < <(find "$runtime" -type f \( -name '*.so' -o -name '*.dylib' -o -path "$runtime/bin/*" \) -print0)
bash macos/build-app.sh "$work" "$app" standalone false
ln -s /Applications "$image/Applications"
hdiutil create -quiet -volname "Research Explorer" -fs HFS+ -format UDZO \
  -srcfolder "$image" "$work/$name"
hdiutil verify "$work/$name"
mv "$work/$name" "$out/$name"
(cd "$out" && shasum -a 256 "$name" > "$name.sha256")
printf 'Built %s\n' "$out/$name"
