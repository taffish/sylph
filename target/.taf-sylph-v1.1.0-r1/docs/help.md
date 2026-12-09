sylph 1.1.0-r1

Purpose:
  Profile metagenomic reads or query containment ANI using explicit databases.

Usage:
  taf-sylph sylph sketch -g genomes/*.fna.gz -o reference -t 8
  taf-sylph sylph profile -d reference.syldb -r reads.fastq.gz -t 8 -o profile.tsv
  taf-sylph sylph query reference.syldb sample.sylsp -o query.tsv
  taf-sylph sylph inspect reference.syldb sample.sylsp -o sketches.yaml

Common tasks:
  taf-sylph sylph profile -d reference.syldb -1 R1.fq.gz -2 R2.fq.gz -o paired.tsv
  taf-sylph sylph sketch -1 R1.fq.gz -2 R2.fq.gz -d samples -t 8
  taf-sylph sylph convert-db-two-screen reference.syldb -o reference-two -t 8
  taf-sylph sylph profile -d reference-two.syl2db -r reads.fq.gz -o profile.tsv
  Two-stage databases require Sylph >=1.0.0. Keep .syldb for small genomes;
  do not assume .syl2db conversion is suitable for every reference collection.

Required inputs and key outputs:
  Genome FASTA / read FASTA or FASTQ; gzip supported.
  .syldb: standard reference sketch; .syl2db: two-stage reference sketch.
  .sylsp: reusable sample sketch; profile/query TSV: hits and ANI statistics.
  Profile TSV additionally contains abundance estimates; inspect emits YAML.
  No production database, taxonomy metadata or trained model is bundled.

Prepare a reusable database:
  Choose a fixed member explicitly; do not download every catalogue.
  taf-sylph sylph-db list
  DBROOT="$HOME/.local/share/taffish/databases/sylph"
  mkdir -p "$DBROOT"
  Member example (choose -c according to your study):
  ID=gtdb-r232-c1000-dbv1
  Each following command installs only $ID beneath the actual host bind.
  Add --dry-run first to inspect source, size, checksum and license.

  Docker:
    TAFFISH_CONTAINER_BACKEND=docker TAFFISH_SYLPH_AUTO_MOUNT=0 \
    TAFFISH_DOCKER_RUN_ARGS="--user $(id -u):$(id -g) -v $DBROOT:/db-install" \
    taf-sylph sylph-db install --id "$ID" --db-root /db-install
  Podman:
    TAFFISH_CONTAINER_BACKEND=podman TAFFISH_SYLPH_AUTO_MOUNT=0 \
    TAFFISH_PODMAN_RUN_ARGS="--userns keep-id -v $DBROOT:/db-install" \
    taf-sylph sylph-db install --id "$ID" --db-root /db-install
  Apptainer:
    TAFFISH_CONTAINER_BACKEND=apptainer TAFFISH_SYLPH_AUTO_MOUNT=0 \
    TAFFISH_APPTAINER_RUN_ARGS="--bind $DBROOT:/db-install" \
    taf-sylph sylph-db install --id "$ID" --db-root /db-install

Read-only reuse (all three backends; set DBROOT and ID):
  TAFFISH_SYLPH_DB_PATH="$DBROOT" taf-sylph sylph-db verify-root --db-root /db
  TAFFISH_SYLPH_DB_PATH="$DBROOT" \
    taf-sylph sylph profile -d "/db/$ID/database.syldb" -r reads.fq.gz -o result.tsv
  Use database.syl2db for a two-stage member. Choose the member explicitly.
  Discovery: explicit DB_PATH, personal root, site root, /opt/taffish root.
  The first root is fully checked and mounted at /db:ro; host Python 3 is needed.
  Bad/empty selected roots fail; no fallback. Large libraries take time to hash.
  AUTO_MOUNT=0 disables discovery. Manual binds: Docker/Podman -v ROOT:/db:ro;
  Apptainer --bind ROOT:/db:ro, via the corresponding RUN_ARGS above.

Immediate notes:
  Admins may prepare /usr/local/share/taffish/databases/sylph once; ordinary
  users reuse it read-only. The installer must own its root. Keep parent paths
  traversable for intended readers; detailed UID/backend setup is in README.
  Only explicit install/fetch uses network. Re-run to resume. A persistent lock
  file is normal; do not delete it. Complete staging recovery: sylph-db recover
  --help. Bad published members block the whole root; no --force or deletion.
  CPU-only native linux/amd64 and linux/arm64; -t sets threads. Reserve space
  for the chosen database and new outputs; conversion creates another database.
  Use fresh output names: upstream -o can overwrite existing files.
  Custom DB: sylph-db import/fetch --help; sylph-tax is separate for taxonomy.
  Paths containing spaces need literal quotes inside the argument, e.g.
    taf-sylph sylph inspect "'data/reference 1.syldb'" -o "'results/info 1.yaml'"
  Automatic roots use physical paths without spaces; spaces need a manual
  quoted bind with AUTO_MOUNT=0. Avoid ':' in bind paths (also ',' for Apptainer).
  See README for full manual-bind, site and recovery setup.

More help:
  taf-sylph sylph profile --help
  taf-sylph sylph-db --help
  https://github.com/taffish/sylph
  https://sylph-docs.github.io/

Wrapper options:
  taf-sylph --help       Show this usage help.
  taf-sylph --version    Show the wrapper version.
  taf-sylph --compile    Print the generated shell.
  taf-sylph -- --help    Show upstream help; subcommands need explicit sylph.
