# breached_top100k.bin

Sorted, de-duplicated 16-byte prefixes of SHA-256 over NFKC + casefold
normalized passwords. Used by `app/services/auth/passwords.py` (SEC-042).
No plain-text password list is stored in this repository.

- Source: "100k most used passwords" published by the UK National Cyber
  Security Centre (NCSC), derived from Have I Been Pwned data, retrieved from SecLists:
  https://github.com/danielmiessler/SecLists/blob/master/Passwords/Common-Credentials/100k-most-used-passwords-NCSC.txt
- Licences: SecLists is MIT; the original NCSC list is published under the
  Open Government Licence v3.0 (attribution: contains public sector information
  licensed under the Open Government Licence v3.0).
- Source file SHA-256 (2026-12-07): c2e5696882c603b76bb67a47ee970897e5a76fc4c3f5547abe3d0ca340c576e (99,840 lines)
- Output: 97,746 entries, SHA-256 d1617e8331994c96db3052b1a8ce0f3c63ff06154e5a73e8a90100fb09a2a13b (pinned by tests/test_passwords.py)
- Rebuild: `python -I scripts/build_breached_list.py <list.txt> backend/app/services/auth/data/breached_top100k.bin`
