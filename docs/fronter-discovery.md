# Fronter dialer discovery (read-only), 2026-12-05 14:37 server time (UTC-5)

Signed in as `Stoneagebrain` through the admin web UI (HTTP Basic auth). Nothing was changed.

## System
- VICIdial 2.14-753a, admin build 200518-0828 (API build 200525-0118)
- 108 users (106 active), 2 campaigns, 238 lists (4 active), 5 in-groups, 3 DIDs
- Yesterday: 222,356 outbound calls, max 40 agents

## Fronter agents are remote-agent lines (bots)
| Remote agent user | Lines | Server | Conf exten | Campaign |
| --- | --- | --- | --- | --- |
| 11011 | 10 | 65.108.232.41 | 201001 | 1001 |
| 11041 | 5 | 65.108.232.41 | 203002 | 1001 |
| 11046 | 5 | 65.108.232.41 | 201001 | 1001 |
| 11001 | 10 | 65.109.88.90 | 203002 | 1001 |
| 11031 | 10 | 65.108.232.41 | 101003 | 1002 |
Total 40 lines: 30 on 1001 (Final Expense), 10 on 1002 (Medicare).

## Campaigns
| ID | Name | Dial method | Level now | Adaptive max | Drop % | Hopper | DNC (internal/campaign) | Xfer conf A |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1001 | Final Expense Bots | RATIO | 0 (stopped) | 3.0 | 3 | 5000 | Y/Y | 7733 |
| 1002 | Medicare Bots | RATIO | 1.9 | not read | not read | not read | Y/Y | (blank) |

## Active lists
| List | Name | Campaign | Last call |
| --- | --- | --- | --- |
| 355 | File 3K FL | 1002 | 2026-12-04 17:04 |
| 356 | File 21K D2 | 1001 | 2026-12-04 19:58 |
| 357 | File 0412 D2 | 1001 | 2026-12-04 19:58 |
| 358 | File 5K D5 | 1001 | 2026-12-04 19:58 |
List IDs run sequentially from 100; new lists continue the sequence (next free after 358 to be checked).

## In-groups on Fronter
AGENTDIRECT, feverifiers, Medverifiers, Verifier (all active, 24 hours).

## Control points found (no API needed)
- **Dial level**: campaign listing (`admin.php?ADD=10`) has a one-field form per campaign: POST `custom_campaign_id`, `custom_auto_dial_level` back to `admin.php?ADD=10`. Level options include 1.5, 2, 2.5, 3, 3.5. Verify by reading `ADD=31&campaign_id=X` field `auto_dial_level`.
- **Live readings**: `AST_timeonVDADall.php?RTajax=1&groups[]=ALL-ACTIVE...` returns DIAL LEVEL, DIALABLE LEADS, HOPPER, DROPPED %, calls waiting ("NO LIVE CALLS WAITING" or count), agents logged in / in calls / waiting / paused / dead / dispo, and a per-agent table (status, campaign, list ID, calls, in-group).
- **Lead loading**: `admin_listloader_fourth_gen.php` with `list_id_override`, `dupcheck` (NONE, DUPLIST, DUPCAMP, DUPSYS, ...90DAY, DUPTITLEALTPHONE...), `usacan_check`, `postalgmt`, `state_conversion`. No DNC option in the loader; DNC is enforced at dial time by the campaign's internal + campaign DNC (both Y).
- **Lists**: list modify page `ADD=311&list_id=X` (active Y/N) to be mapped next.

## Account permissions (Stoneagebrain)
Level 9, ADMIN group, every modify and delete permission, `vdc_agent_api_access=1`, `api_allowed_functions=ALL_FUNCTIONS`.
Recommendation: remove delete permissions (lists, campaigns, users, DNC, ingroups, etc.); the AI never deletes.
