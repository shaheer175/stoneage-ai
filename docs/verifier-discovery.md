# Verifier dialer discovery (read-only), 2026-12-05 14:56 server time (UTC-5)

Signed in as `Stoneagebrain` (level 8, group stoneagenew) through the admin web UI. Nothing was changed.

## System
- VICIdial 2.14-923a, admin build 240706-2332
- 41 users (39 active): 33 agents at level 1 in group `stoneagenew`, plus `closer_access`, `Manan` and `Stoneagebrain` at level 8
- Yesterday: 3,688 calls (3,575 inbound, 107 outbound), max 19 agents

## How Fronter transfers arrive
| Fronter campaign | Carrier DID on Verifier | In-group | Verifier campaign taking it |
| --- | --- | --- | --- |
| 1001 Final Expense Bots (xfer conf A 7733) | 12312354146 (xdialDIDFE) | XdialFE | 001 Final Expense Verification |
| 1002 Medicare Bots | 12312354187 (xdialDIDMed) | Xdialmed | 002 Medicare Verification |
| (second tier) | n/a | medicare_002 (transfer group of 002) | Medicare (Medicare LA) |
DID 15012321128 routes to in-group sip2sip, also taken by campaign 001.

## Campaigns
| ID | Name | Active | Inbound allowed | Closer in-groups |
| --- | --- | --- | --- | --- |
| 001 | Final Expense Verification | Y | Y | XdialFE, sip2sip |
| 002 | Medicare Verification | Y | Y | Xdialmed (transfers to medicare_002) |
| Medicare | Medicare LA | Y | Y | medicare_002 |
| FE_Self | Final Expense Self | N | | |

## Lists
Lists 1000 and 1001 (active) belong to inactive campaign FE_Self; 998/999 are defaults. The AI never uploads or changes lists here.

## What the AI reads here (read only)
- Real-time report `AST_timeonVDADall.php` filtered to campaigns 001, 002, Medicare and in-groups XdialFE, Xdialmed, medicare_002: calls waiting, agents logged in / in calls / waiting / paused.
- Queue signal for the Fronter rules: calls waiting in XdialFE (for campaign 1001) and Xdialmed (for 1002), with agents available in 001 and 002.
