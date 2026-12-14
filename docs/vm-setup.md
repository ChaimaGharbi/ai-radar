# The store and the collector on the VM

Why this exists: a "nightly collector" is only nightly if something runs it every night without my
laptop. The store lives with it, and my laptop reaches it through an SSH tunnel (ADR-0008).

```
laptop                                  Oracle VM (Arm, Ubuntu)
  agent, MCP servers                      cron 03:05 UTC -> collector
        |                                        |
        +--- ssh -L 5433:127.0.0.1:5432 ---> Postgres (127.0.0.1 only)
```

## Once, on the VM

Check there is room and that nothing already uses the port:

    df -h /                 # disk left
    free -m                 # memory
    ss -ltnp | grep 5432    # expect nothing: no other Postgres

Get the code and a Python:

    git clone https://github.com/ChaimaGharbi/ai-radar.git ~/ai-radar
    cd ~/ai-radar
    curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.bashrc
    uv venv && uv pip install -r requirements-base.txt   # collector only: no MCP, no model, no tracing

Settings. The password is new and only used here:

    PGPASS=$(openssl rand -hex 16)
    cat > .env <<ENV
    POSTGRES_PASSWORD=$PGPASS
    DATABASE_URL=postgresql://radar:$PGPASS@127.0.0.1:5432/radar
    RADAR_GITHUB_TOKEN=<the read-only token>
    ENV
    chmod 600 .env          # only my user can read it
    unset PGPASS

Start the store and fill it:

    docker compose up -d
    docker compose ps                      # wait for "healthy"
    scripts/collect_nightly.sh --days 14   # a few minutes
    tail -f logs/collect-*.log             # watch it, Ctrl+C to stop watching

## Every night

    crontab -e

Add one line. B's jobs run at :20 and :40 past every hour (silver, gold) and at 02:30 (archive),
so 03:05 sits in a gap: the nightly run takes about 2 minutes and is done well before 03:20.

    5 3 * * * /home/ubuntu/ai-radar/scripts/collect_nightly.sh

Prove it works **without waiting for tonight**. Cron runs with almost no settings and a bare PATH,
which is where most cron jobs fail. This runs the script the way cron will:

    env -i /home/ubuntu/ai-radar/scripts/collect_nightly.sh && tail -5 logs/collect-*.log

## From the laptop

Open the tunnel (leave this terminal running):

    ssh -N -L 5433:127.0.0.1:5432 radar-vm

`-N` means "no shell, just the tunnel". `-L 5433:127.0.0.1:5432` means "anything I send to port 5433
here, send it through this SSH connection to port 5432 on the VM". Postgres on the VM stays closed to
the internet: the only way in is this encrypted connection.

In the laptop's `.env`:

    DATABASE_URL=postgresql://radar:<the VM password>@127.0.0.1:5433/radar

Check it:

    psql "$DATABASE_URL" -c "SELECT count(*) FROM items"

## Updating the code on the VM

By hand, never from cron: an untested push would run unattended at 3 a.m.

    cd ~/ai-radar && git pull && uv pip install -r requirements-base.txt
