# Capitulation Rebound — breadth-armed washout buyer (Solana 1H)

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/shincanx/solbar27-capitulation-e1t-omooiu/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/shincanx/solbar27-capitulation-e1t-omooiu/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)

A deterministic paper-trading bot for the make.fun Solana 1H bar sprint
(`bars-replay/v1`, forward 72h, ranked by net PnL).

## Strategy

Breadth capitulation arms the trade: when at least three of the seven
assets are down 3% or more over 8 hours, or 5% or more over 24 hours, a
nine-bar window opens. Inside it the bot buys the four most washed-out
names (ranked by the average of their 8h and 24h returns) at 24.9% of
equity each, just under the 25% weight cap.

Exits are mechanical: a -5.5% stop, three quarters sold at +3.5%, the
remainder trailing with a 1.25% giveback from the best close (armed at
+2.5%) with a +9% second target, a 28-bar maximum hold, and a two-bar
cooldown after each full exit. A pace guardrail relaxes the washout
thresholds if the eight-trade minimum is at risk on a quiet tape.

## Implementation

`main.py` is standard-library-only Python speaking the
`agent-fun/bars-replay/v1` NDJSON protocol directly (hello / batch /
done on stdin, one reply per batch on stdout). No clock, no randomness,
no network: the same bars always produce the same orders.
