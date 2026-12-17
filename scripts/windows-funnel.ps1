# Give the Mono-Listen server a public HTTPS address with Tailscale Funnel, so friends'
# phones can reach it without Tailscale. Run on the server PC (admin PowerShell or SSH).
#   https://<this-pc>.<tailnet>.ts.net/  ->  http://127.0.0.1:8737
# Every request still needs a login key (see monolisten/users.py), and wrong keys are
# rate limited. Undo with:  tailscale funnel --https=443 off
#
# The first run may print a link to turn on HTTPS certificates and Funnel for the tailnet
# (Tailscale admin console). Open it, approve, and run this again.
$ErrorActionPreference = "Stop"
$ts = "C:\Program Files\Tailscale\tailscale.exe"
& $ts funnel --bg 8737
& $ts funnel status
