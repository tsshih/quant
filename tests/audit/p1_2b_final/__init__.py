"""Final independent Phase 1.2B re-audit test suite (Phase 1.2B.1 & 1.2B.2 verification).

Zero production code modified; zero existing audit tests modified.
Contains an independent chronological investor ledger (50-digit Decimal) that tracks:
- held shares
- cash distributions
- dividend entitlement (strictly ex-date open entry vs cum-ex open exit)
- share conversion across sequential dates and suspensions
- reinvestment at valid market close only (never fabricating halt prices)
- entry and exit values
- unsupported / invalid financial events
"""
