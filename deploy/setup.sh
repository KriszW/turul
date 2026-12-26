#!/bin/sh
# Create the secrets of a new installation. Existing files are never replaced.
#
#   sh deploy/setup.sh            a new installation
#   sh deploy/setup.sh new-key    put a new key for linked accounts before the older ones
#
# The folder is closed to other people on this machine. The files inside are readable
# because each container only sees the ones it is given, under its own user.
set -eu
cd "$(dirname "$0")"
umask 022

if [ "${1:-}" = new-key ]; then
  { head -c 32 /dev/urandom | base64 | tr -d '\n'; echo; cat secrets/vault.key; } > secrets/vault.key.new
  chmod 444 secrets/vault.key.new
  mv -f secrets/vault.key.new secrets/vault.key
  echo "secrets/vault.key now has $(wc -l < secrets/vault.key) keys. Recreate the api and the worker."
  exit
elif [ $# -gt 0 ]; then
  echo "usage: setup.sh [new-key]" >&2
  exit 2
fi

mkdir -p secrets/models secrets/sign-ins secrets/tls config/context
chmod 700 secrets
chmod 755 secrets/models secrets/sign-ins secrets/tls

password() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }
keep() {
  if [ -e "secrets/$1" ]; then
    echo "kept     secrets/$1"
  else
    printf '%s\n' "$2" > "secrets/$1"
    chmod 444 "secrets/$1"
    echo "created  secrets/$1"
  fi
}

keep admin-password "$(password)"
keep runtime-password "$(password)"
keep vault.key "$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
admin=$(cat secrets/admin-password)
runtime=$(cat secrets/runtime-password)
keep admin-postgres "postgresql://postgres:$admin@postgres:5432/turul"
keep admin-mongo "mongodb://root:$admin@mongo:27017/turul?authSource=admin"
keep runtime-postgres "postgresql://turul_app:$runtime@postgres:5432/turul"
keep runtime-mongo "mongodb://turul_app:$runtime@mongo:27017/turul"

if [ ! -e .env ]; then
  cp env.example .env
  echo "created  .env"
fi
cat <<'END'

Next:
  1. Put your definitions in deploy/config/context and your grants in deploy/config/grants.yaml.
  2. Put one key per operator-paid model in deploy/secrets/models, named like the model.
     Put the client secret of each sign-in that needs one in deploy/secrets/sign-ins,
     named like the provider. Put the certificate and its key in deploy/secrets/tls.
     Make all of them mode 444.
  3. Fill in deploy/.env.
  4. docker compose -f deploy/compose.yaml run --rm check
  5. docker compose -f deploy/compose.yaml up -d

Back up secrets/vault.key somewhere safe and apart from the databases.
END
