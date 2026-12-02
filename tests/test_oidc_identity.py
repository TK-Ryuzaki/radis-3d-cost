from __future__ import annotations

import unittest

from app.sso import normalize_oidc_fqdn, oidc_identity


def settings() -> dict[str, str]:
    return {
        "oidc_fqdn": "LDAP.RADISLABS.COM.",
        "oidc_groups_claim": "groups",
        "oidc_admin_group": "3dcost_Admin",
        "oidc_quotes_group": "3dcost_Devis",
        "oidc_billing_group": "3dcost_Facturation",
        "oidc_stock_group": "3dcost_GestionStock",
        "oidc_budget_group": "3dcost_Budget",
    }


class OIDCIdentityTests(unittest.TestCase):
    def test_fqdn_is_normalized_and_rejects_urls_or_single_labels(self) -> None:
        self.assertEqual(normalize_oidc_fqdn(" LDAP.RADISLABS.COM. "), "ldap.radislabs.com")
        for invalid in ("", "ldap", "https://ldap.example.com", "192.168.1.1", "ldap..example.com"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_oidc_fqdn(invalid)


    def test_oidc_identity_strips_directory_suffix_and_uses_name_claim(self) -> None:
        user = oidc_identity(
            {
                "sub": "opaque-subject",
                "preferred_username": "anthony@ldap.radislabs.com",
                "name": "Anthony Agostinese@ldap.radislabs.com",
                "email": "anthony@example.net",
                "department": "Laboratoire@ldap.radislabs.com",
                "employeeNumber": "42",
                "groups": [
                    "Nextcloud@ldap.radislabs.com",
                    "3dcost_Admin@ldap.radislabs.com",
                    "3dcost_Facturation@ldap.radislabs.com",
                ],
                "iss": "https://identity.example.net",
                "access_token": "never-store-this",
                "custom_secret": "never-display-this",
            },
            settings(),
        )

        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user["username"], "anthony")
        self.assertEqual(user["display_name"], "Anthony Agostinese")
        self.assertEqual(user["roles"], ["admin", "billing"])
        self.assertEqual(user["profile_claims"]["email"], "anthony@example.net")
        self.assertEqual(user["profile_claims"]["department"], "Laboratoire")
        self.assertEqual(user["profile_claims"]["employeeNumber"], "42")
        self.assertEqual(user["profile_claims"]["groups"], ["3dcost_Admin", "3dcost_Facturation"])
        self.assertNotIn("sub", user["profile_claims"])
        self.assertNotIn("iss", user["profile_claims"])
        self.assertNotIn("access_token", user["profile_claims"])
        self.assertNotIn("custom_secret", user["profile_claims"])


    def test_oidc_identity_parses_delimited_group_claims_and_rejects_unmapped_groups(self) -> None:
        mapped = oidc_identity(
            {"email": "anthony@example.net", "groups": "3dcost_Devis@ldap.radislabs.com;Other@ldap.radislabs.com"},
            settings(),
        )
        unmapped = oidc_identity(
            {"email": "anthony@example.net", "groups": ["Nextcloud@ldap.radislabs.com"]},
            settings(),
        )

        self.assertIsNotNone(mapped)
        assert mapped is not None
        self.assertEqual(mapped["roles"], ["quotes"])
        self.assertIsNone(unmapped)


if __name__ == "__main__":
    unittest.main()
