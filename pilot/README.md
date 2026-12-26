# Pilot validation (dry run)

`python -m pilot.dry_run` runs the client against two in-process mock Tuya devices (protocol 3.3 and 3.4) on localhost. It never touches Home Assistant or real devices.

Next stage (needs owner input): a scratch HA container with this component and 1-2 real devices (local key + IP), kept separate from production HA.
