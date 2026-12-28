#!/bin/zsh
# Installs everything Local Studio needs. Safe to run again: finished steps are skipped.
# Models and results go to ~/LocalAI. To use another place: LOCALAI_HOME=/path ./setup.sh
set -e
D=${0:A:h}; BASE=${LOCALAI_HOME:-$HOME/LocalAI}
LTX_COMMIT=09df30a36c42d67145067b93da53b24e5faf270c
LTX_WEIGHTS=746ca9aacb697d2c739f544d68b584214dedcc75
ZIMAGE_WEIGHTS=4ccff28917346aa9daae49cd3c477cf5260a242c
step() { print -P "\n%B$1%b" }
fail() { echo "$1" >&2; exit 1 }

[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || fail "This needs a Mac with Apple silicon (M1 or newer)."
RAM=$(( $(sysctl -n hw.memsize) / 1073741824 ))
(( RAM >= 32 )) || echo "This Mac has $RAM GB of memory. Images may work, but videos probably will not."

step "1/5  Tools"
for tool in git uv ffmpeg; do
  if ! command -v $tool >/dev/null; then
    command -v brew >/dev/null || fail "$tool is missing. Install Homebrew from https://brew.sh, then run this again."
    brew install $tool
  fi
done

mkdir -p $BASE/models $BASE/output
if [[ ! -f $BASE/models/ltx-2.5-q8/transformer-distilled.safetensors || ! -d $BASE/models/z-image-turbo-q8/transformer ]]; then
  FREE=$(( $(df -k $BASE | tail -1 | awk '{print $4}') / 1048576 ))
  (( FREE >= 60 )) || fail "The models need about 60 GB of free space. This disk has $FREE GB."
fi

step "2/5  Image program (mflux)"
if command -v mflux-generate-z-image-turbo >/dev/null || [[ -x $HOME/.local/bin/mflux-generate-z-image-turbo ]]; then echo "Already installed."
else uv tool install --python 3.12 mflux==0.25.0; fi

step "3/5  Video program (ltx-2-mlx)"
if [[ ! -d $BASE/ltx-2-mlx ]]; then
  git clone --quiet https://github.com/dgrauet/ltx-2-mlx.git $BASE/ltx-2-mlx
  git -C $BASE/ltx-2-mlx checkout --quiet $LTX_COMMIT
fi
if [[ -x $BASE/ltx-2-mlx/.venv/bin/ltx-2-mlx ]]; then echo "Already installed."
else (cd $BASE/ltx-2-mlx && uv sync --frozen --python 3.12); fi

step "4/5  Models (about 52 GB, this takes a while)"
hf() { uvx --quiet --from huggingface_hub hf download "$@" >/dev/null }
hf mflux-community/z-image-turbo-mflux-q8 --revision $ZIMAGE_WEIGHTS --local-dir $BASE/models/z-image-turbo-q8
hf dgrauet/ltx-2.5-mlx-q8 --revision $LTX_WEIGHTS --local-dir $BASE/models/ltx-2.5-q8 \
  --exclude "transformer-dev.safetensors" --exclude "*lora*"

step "5/5  The page"
[[ -x $D/.venv/bin/python ]] || uv venv --quiet --python 3.12 $D/.venv
uv pip install --quiet --python $D/.venv/bin/python -r $D/requirements.txt

print -P "\n%BDone.%b Start it with: ./localstudio"
[[ -z "$LOCALAI_HOME" ]] || echo "Keep LOCALAI_HOME=$LOCALAI_HOME set when you start it."
