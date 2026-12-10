# Revisit a reviewed vacancy

This optional client only talks to a catalog already running on the same computer.
It is off during normal searches. The standalone Hireex application needs no
catalog. Start with the fictional entry in docs/examples/catalog-check.json.

    python -m domain.vacancy_catalog job_5ffdfe9f822c07fadfbf9581a2a9f1cf500ae2fdb630ba0f939c369571c63e48 --since 1

Use --compare to see the source claims. Omit both options to check the latest
view. A revision cursor belongs to one catalog. Use next_since_revision if
has_more is true. Revisit always checks expiration even if the change feed
is empty. Missing and expired sources, withdrawals, outages and rate limits
return an unknown status. They never mark an application closed. A funding
announcement is not a vacancy. There is no background polling or automatic
retry. Forgetting an entry removes it from the in-memory cache immediately.

Only the public fingerprint and the optional cursor cross the loopback
connection. A fingerprint is a stable public reference, not a secret. Do not
put a profile, email or private URL into a public vacancy lookup.
