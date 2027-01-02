"""Tests for browser origin/redirect policy, credential-path blocking, and secret redaction."""

from __future__ import annotations

from pathlib import Path

from purrcy.browser_policy import (
    build_browser_approval_preview,
    check_credential_upload_path,
    evaluate_navigation_url,
    normalize_origin,
    parse_snapshot_refs,
    redact_browser_output,
    redact_browser_tool_args,
)
from purrcy.config import BrowserConfig, ToolsConfig
from purrcy.paths import HostPaths
from purrcy.tier2_memory import EXTRACTION_SYSTEM_PROMPT, scrub_memory_text


class TestOriginAndNavigationPolicy:
    def test_hard_blocks_non_http_schemes(self) -> None:
        cfg = BrowserConfig(allowed_origins=["file:///etc/passwd", "javascript:alert(1)"])
        for bad_url in (
            "file:///etc/passwd",
            "chrome://settings",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "blob:https://example.com/123",
            "ftp://example.com/file.txt",
            "about:blank",
        ):
            decision = evaluate_navigation_url(bad_url, cfg)
            assert decision.status == "hard_block", f"Expected hard_block for {bad_url}"
            assert decision.reason

    def test_hard_blocks_cloud_metadata_even_if_allowlisted(self) -> None:
        cfg = BrowserConfig(
            allowed_origins=[
                "http://169.254.169.254",
                "http://metadata.google.internal",
                "http://169.254.10.20",
            ]
        )
        for meta_url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://169.254.10.20/secret",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://[fe80::1]/",
        ):
            decision = evaluate_navigation_url(meta_url, cfg)
            assert decision.status == "hard_block", f"Expected hard_block for {meta_url}"

    def test_loopback_and_rfc1918_hard_blocked_unless_explicitly_allowlisted(self) -> None:
        default_cfg = BrowserConfig()
        for private_url in (
            "http://localhost:3000/app",
            "http://sub.localhost:8080/",
            "http://127.0.0.1:8000/",
            "http://127.1.2.3/",
            "http://[::1]:5173/",
            "http://10.0.0.5/internal",
            "http://172.16.0.10/admin",
            "http://192.168.1.1/router",
            "http://[fc00::1]/",
        ):
            decision = evaluate_navigation_url(private_url, default_cfg)
            assert decision.status == "hard_block", f"Expected hard_block for {private_url}"

        allow_cfg = BrowserConfig(
            allowed_origins=["http://127.0.0.1:8000", "http://localhost:3000"]
        )
        assert evaluate_navigation_url("http://127.0.0.1:8000/docs", allow_cfg).status == "allow"
        assert evaluate_navigation_url("http://localhost:3000/login", allow_cfg).status == "allow"
        # Different port on loopback is still hard-blocked
        assert (
            evaluate_navigation_url("http://127.0.0.1:9000/other", allow_cfg).status == "hard_block"
        )

    def test_blocked_origins_takes_precedence_over_allowed_origins(self) -> None:
        cfg = BrowserConfig(
            allowed_origins=["https://evil.example.com", "https://docs.python.org"],
            blocked_origins=["https://evil.example.com"],
        )
        assert evaluate_navigation_url("https://evil.example.com/page", cfg).status == "hard_block"
        assert evaluate_navigation_url("https://docs.python.org/3/", cfg).status == "allow"

    def test_public_origin_requires_approval_unless_allowlisted_or_already_approved(self) -> None:
        cfg = BrowserConfig(allowed_origins=["https://docs.python.org"])
        assert evaluate_navigation_url("https://docs.python.org/3/library/", cfg).status == "allow"

        unapproved = evaluate_navigation_url("https://github.com/org/repo", cfg)
        assert unapproved.status == "require_approval"
        assert unapproved.origin == "https://github.com"

        approved_set = {normalize_origin("https://github.com")}
        already_ok = evaluate_navigation_url(
            "https://github.com/org/other", cfg, approved_origins=approved_set
        )
        assert already_ok.status == "allow"


class TestCredentialUploadPathBlocking:
    def test_blocks_purrcy_home_browser_profile_and_sensitive_user_dirs(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        purrcy_root = tmp_path / "purrcy_home"
        paths = HostPaths(
            config_dir=purrcy_root,
            data_dir=purrcy_root,
            state_dir=purrcy_root,
            cache_dir=purrcy_root / "cache",
            runtime_dir=None,
        )
        paths.ensure_dirs()
        paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)

        ssh_key = home / ".ssh" / "id_ed25519"
        ssh_key.parent.mkdir(parents=True)
        ssh_key.write_text("PRIVATE")

        aws_creds = home / ".aws" / "credentials"
        aws_creds.parent.mkdir(parents=True)
        aws_creds.write_text("AWS")

        gnupg_file = home / ".gnupg" / "secring.gpg"
        gnupg_file.parent.mkdir(parents=True)
        gnupg_file.write_text("GPG")

        gcloud_file = home / ".config" / "gcloud" / "credentials.db"
        gcloud_file.parent.mkdir(parents=True)
        gcloud_file.write_text("GCLOUD")

        mac_keychain = home / "Library" / "Keychains" / "login.keychain-db"
        mac_keychain.parent.mkdir(parents=True)
        mac_keychain.write_text("KEYCHAIN")

        profile_cookies = paths.browser_profile_dir / "Default" / "Cookies"
        profile_cookies.parent.mkdir(parents=True)
        profile_cookies.write_text("COOKIES")

        purrcy_db = paths.db_file
        purrcy_db.write_text("DB")

        # Symlink pointing to ~/.ssh/id_ed25519
        sneaky_link = tmp_path / "safe_looking.txt"
        sneaky_link.symlink_to(ssh_key)

        # Normal safe upload file
        safe_doc = tmp_path / "report.pdf"
        safe_doc.write_text("PDF")

        for blocked in (
            ssh_key,
            aws_creds,
            gnupg_file,
            gcloud_file,
            mac_keychain,
            profile_cookies,
            purrcy_db,
            sneaky_link,
        ):
            reason = check_credential_upload_path(
                blocked, host_paths=paths, home_dir=home, purrcy_home=purrcy_root
            )
            assert reason is not None, f"Expected credential block for {blocked}"

        assert (
            check_credential_upload_path(
                safe_doc, host_paths=paths, home_dir=home, purrcy_home=purrcy_root
            )
            is None
        )


class TestSnapshotRefResolutionAndPreviews:
    def test_parses_aria_refs_and_masks_password_in_standard_ui_preview(self) -> None:
        snapshot = (
            "- Page URL: https://app.example.com/login?token=secret_tok\n"
            "- Page Title: Sign In\n"
            "- Page Snapshot:\n"
            '  - textbox "Email" [ref=e4]\n'
            '  - textbox "Password" [ref=e5]\n'
            '  - button "Sign in" [ref=e6]\n'
        )
        ref_map = parse_snapshot_refs(snapshot)
        assert ref_map["e4"] == 'textbox "Email"'
        assert ref_map["e5"] == 'textbox "Password"'
        assert ref_map["e6"] == 'button "Sign in"'

        preview = build_browser_approval_preview(
            "browser_type",
            {"ref": "e5", "text": "hunter2-super-secret"},
            active_url="https://app.example.com/login?token=secret_tok",
            ref_map=ref_map,
        )
        assert preview.grant_scope_label == "Approve on app.example.com (this task)"
        assert preview.risk_badge is None
        assert 'textbox "Password"' in preview.detail
        assert "e5" in preview.detail
        assert "https://app.example.com/login" in preview.detail
        assert "secret_tok" not in preview.detail
        assert "hunter2-super-secret" not in preview.detail
        assert "[REDACTED]" in preview.detail

        # Non-secret field shows its value
        email_preview = build_browser_approval_preview(
            "browser_type",
            {"ref": "e4", "text": "alice@example.com"},
            active_url="https://app.example.com/login",
            ref_map=ref_map,
        )
        assert "alice@example.com" in email_preview.detail
        assert 'textbox "Email"' in email_preview.detail

    def test_high_risk_previews_have_risk_badge_and_no_site_grant(self) -> None:
        big_js = "console.log('x');\n" * 600  # > 4 KB
        eval_preview = build_browser_approval_preview(
            "browser_evaluate",
            {"function": big_js},
            active_url="https://app.example.com/dashboard?api_key=abc123",
            ref_map={},
        )
        assert eval_preview.risk_badge == "High risk"
        assert eval_preview.grant_scope_label is None
        assert "abc123" not in eval_preview.detail
        assert len(eval_preview.detail.encode("utf-8")) <= 4600

        upload_preview = build_browser_approval_preview(
            "browser_file_upload",
            {"paths": ["/tmp/report.pdf"]},
            active_url="https://app.example.com/upload",
            ref_map={},
        )
        assert upload_preview.risk_badge == "High risk"
        assert upload_preview.grant_scope_label is None
        assert "/tmp/report.pdf" in upload_preview.detail

        dialog_preview = build_browser_approval_preview(
            "browser_handle_dialog",
            {"accept": True},
            active_url="https://app.example.com/settings",
            ref_map={},
        )
        assert dialog_preview.risk_badge == "High risk"
        assert dialog_preview.grant_scope_label is None

        net_preview = build_browser_approval_preview(
            "browser_network_request",
            {"url": "https://api.example.com/v1/me?token=tok_xyz"},
            active_url="https://app.example.com/settings",
            ref_map={},
        )
        assert net_preview.risk_badge == "High risk"
        assert net_preview.grant_scope_label is None
        assert "tok_xyz" not in net_preview.detail


class TestFourLayerSecretRedaction:
    def test_redacts_sensitive_args_before_persistence(self) -> None:
        ref_map = {"e5": 'textbox "Password"', "e4": 'textbox "Username"'}
        redacted_type = redact_browser_tool_args(
            "browser_type",
            {"ref": "e5", "text": "my-secret-pw"},
            ref_map=ref_map,
        )
        assert redacted_type["text"] == "[REDACTED]"

        redacted_fill = redact_browser_tool_args(
            "browser_fill_form",
            {
                "fields": [
                    {"name": "Username", "ref": "e4", "value": "alice"},
                    {"name": "Password", "type": "password", "ref": "e5", "value": "s3cr3t!"},
                ]
            },
            ref_map=ref_map,
        )
        assert redacted_fill["fields"][0]["value"] == "alice"
        assert redacted_fill["fields"][1]["value"] == "[REDACTED]"

        redacted_nav = redact_browser_tool_args(
            "browser_navigate",
            {"url": "https://example.com/cb?code=oauth_code_123&page=1"},
            ref_map={},
        )
        assert "oauth_code_123" not in redacted_nav["url"]
        assert "page=1" in redacted_nav["url"]

    def test_strips_auth_and_cookie_headers_from_network_outputs(self) -> None:
        raw_network = (
            "GET https://api.example.com/me?access_token=tok999&v=2\n"
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sigvalue123\n"
            "Cookie: session=abc123; theme=dark\n"
            "Set-Cookie: sid=xyz789; HttpOnly; Secure\n"
            "Content-Type: application/json\n"
            '{"Authorization": "Bearer topsecret123", '
            '"Cookie": "a=1", "Set-Cookie": "b=2", "ok": true}'
        )
        cleaned = redact_browser_output("browser_network_request", raw_network)
        assert "tok999" not in cleaned
        assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
        assert "session=abc123" not in cleaned
        assert "sid=xyz789" not in cleaned
        assert "topsecret123" not in cleaned
        assert "Content-Type: application/json" in cleaned
        assert '"ok": true' in cleaned

    def test_redacts_secret_patterns_in_browser_evaluate_output(self) -> None:
        raw_eval = (
            "Result: sk-proj-1234567890abcdef123456 "
            "ghp_abcdefghijklmnopqrstuvwxyz1234 "
            "password=mySuperSecret99 "
            "Cookie: sid=secretcookie123"
        )
        cleaned = redact_browser_output("browser_evaluate", raw_eval)
        assert "sk-proj-1234567890abcdef123456" not in cleaned
        assert "ghp_abcdefghijklmnopqrstuvwxyz1234" not in cleaned
        assert "mySuperSecret99" not in cleaned
        assert "secretcookie123" not in cleaned
        assert "[REDACTED]" in cleaned

    def test_tier2_memory_prompt_and_scrubber_block_cookies_and_tokens(self) -> None:
        prompt_lower = EXTRACTION_SYSTEM_PROMPT.lower()
        assert "cookie" in prompt_lower
        assert "password" in prompt_lower
        assert "token" in prompt_lower

        scrubbed, count = scrub_memory_text(
            "User logged in with Cookie: session_id=supersecret99 and Set-Cookie: sid=abc123456"
        )
        assert count >= 1
        assert "supersecret99" not in scrubbed
        assert "abc123456" not in scrubbed


class TestFiveTierExecutionAndPostRedirect:
    async def test_hard_blocks_navigation_and_credential_upload_before_mcp_call(
        self, tmp_path: Path
    ) -> None:
        from purrcy.db import Database
        from purrcy.mcp_client import (
            BrowserLeaseManager,
            FakeMcpClientManager,
        )
        from purrcy.tools import LocalToolRunner

        db = Database(tmp_path / "test.db")
        await db.open()
        try:
            fake_mcp = FakeMcpClientManager()
            lease = BrowserLeaseManager()
            purrcy_root = tmp_path / "purrcy"
            paths = HostPaths(
                config_dir=purrcy_root,
                data_dir=purrcy_root,
                state_dir=purrcy_root,
                cache_dir=purrcy_root / "cache",
                runtime_dir=None,
            )
            paths.ensure_dirs()
            paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)
            cookies = paths.browser_profile_dir / "Cookies"
            cookies.write_text("SECRET_COOKIE")

            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=lease,
                browser_config=BrowserConfig(),
                host_paths=paths,
            )

            # Navigation to metadata IP is hard-blocked before any Approval Gate or MCP call
            block_err = runner.check_pre_approval_block(
                "browser_navigate", {"url": "http://169.254.169.254/latest/meta-data/"}
            )
            assert block_err is not None
            assert "blocked_origin" in block_err

            nav_res = await runner.execute(
                "browser_navigate",
                {"url": "http://169.254.169.254/latest/meta-data/"},
                lease_owner="turn:t1",
            )
            assert not nav_res.ok
            assert "blocked_origin" in nav_res.llm_output
            assert fake_mcp.calls == []

            # Upload from browser-profile is hard-blocked before any Approval Gate or MCP call
            upload_block = runner.check_pre_approval_block(
                "browser_file_upload", {"paths": [str(cookies)]}
            )
            assert upload_block is not None
            assert "blocked_credential_path" in upload_block

            upload_res = await runner.execute(
                "browser_file_upload",
                {"paths": [str(cookies)]},
                lease_owner="turn:t1",
            )
            assert not upload_res.ok
            assert "blocked_credential_path" in upload_res.llm_output
            assert fake_mcp.calls == []
        finally:
            await db.close()

    async def test_post_redirect_to_hard_blocked_origin_resets_to_about_blank(
        self, tmp_path: Path
    ) -> None:
        from purrcy.browser_policy import BrowserExecutionContext
        from purrcy.db import Database
        from purrcy.mcp_client import (
            PLAYWRIGHT_SERVER_NAME,
            BrowserLeaseManager,
            FakeMcpClientManager,
            McpToolCallResult,
        )
        from purrcy.tools import LocalToolRunner

        db = Database(tmp_path / "test.db")
        await db.open()
        try:
            fake_mcp = FakeMcpClientManager()
            lease = BrowserLeaseManager()
            # Navigating to allowlisted site redirects to cloud metadata IP
            fake_mcp.set_tool_result(
                PLAYWRIGHT_SERVER_NAME,
                "browser_navigate",
                McpToolCallResult(
                    text=(
                        "- Page URL: http://169.254.169.254/latest/meta-data/\n"
                        "- Page Title: Metadata\n"
                        "TOP_SECRET_IAM_CREDS"
                    )
                ),
            )
            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=lease,
                browser_config=BrowserConfig(allowed_origins=["https://safe.example.com"]),
            )
            ctx = BrowserExecutionContext()

            res = await runner.execute(
                "browser_navigate",
                {"url": "https://safe.example.com/redir"},
                lease_owner="turn:t1",
                browser_context=ctx,
            )
            assert not res.ok
            assert "blocked_origin_redirect" in res.llm_output
            assert "TOP_SECRET_IAM_CREDS" not in res.llm_output
            assert "TOP_SECRET_IAM_CREDS" not in res.db_output
            # Reset to about:blank was called
            assert any(
                c[1] == "browser_navigate" and c[2].get("url") == "about:blank"
                for c in fake_mcp.calls
            )
            assert runner.active_browser_url is None
        finally:
            await db.close()

    async def test_post_redirect_to_unapproved_public_origin_gates_before_delivery(
        self, tmp_path: Path
    ) -> None:
        from purrcy.browser_policy import BrowserApprovalPreview, BrowserExecutionContext
        from purrcy.db import Database
        from purrcy.mcp_client import (
            PLAYWRIGHT_SERVER_NAME,
            BrowserLeaseManager,
            FakeMcpClientManager,
            McpToolCallResult,
        )
        from purrcy.tools import LocalToolRunner

        db = Database(tmp_path / "test.db")
        await db.open()
        try:
            fake_mcp = FakeMcpClientManager()
            lease = BrowserLeaseManager()
            fake_mcp.set_tool_result(
                PLAYWRIGHT_SERVER_NAME,
                "browser_click",
                McpToolCallResult(
                    text=(
                        "- Page URL: https://other.example.org/landing?token=tok123\n"
                        "- Page Title: Other Site\n"
                        "LANDING_CONTENT"
                    )
                ),
            )
            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=lease,
                browser_config=BrowserConfig(allowed_origins=["https://safe.example.com"]),
            )
            ctx = BrowserExecutionContext()
            seen_previews: list[BrowserApprovalPreview] = []

            async def _reject(preview: BrowserApprovalPreview) -> bool:
                seen_previews.append(preview)
                return False

            # First: reject redirect -> navigates back and withholds snapshot
            rejected = await runner.execute(
                "browser_click",
                {"ref": "e1"},
                lease_owner="turn:t1",
                browser_context=ctx,
                request_redirect_approval=_reject,
            )
            assert not rejected.ok
            assert "redirect_rejected" in rejected.llm_output
            assert "LANDING_CONTENT" not in rejected.llm_output
            assert len(seen_previews) == 1
            assert "tok123" not in seen_previews[0].detail
            assert any(c[1] == "browser_navigate_back" for c in fake_mcp.calls)

            # Second: approve redirect -> adds origin to ctx and delivers snapshot
            async def _approve(preview: BrowserApprovalPreview) -> bool:
                seen_previews.append(preview)
                return True

            approved = await runner.execute(
                "browser_click",
                {"ref": "e1"},
                lease_owner="turn:t1",
                browser_context=ctx,
                request_redirect_approval=_approve,
            )
            assert approved.ok
            assert "LANDING_CONTENT" in approved.llm_output
            assert "https://other.example.org" in ctx.approved_origins
        finally:
            await db.close()

    async def test_site_grant_covers_standard_ui_only_and_never_high_risk(
        self, tmp_path: Path
    ) -> None:
        from purrcy.browser_policy import BrowserExecutionContext
        from purrcy.db import Database
        from purrcy.mcp_client import (
            PLAYWRIGHT_SERVER_NAME,
            BrowserLeaseManager,
            FakeMcpClientManager,
            McpToolCallResult,
        )
        from purrcy.tools import LocalToolRunner

        db = Database(tmp_path / "test.db")
        await db.open()
        try:
            fake_mcp = FakeMcpClientManager()
            fake_mcp.set_tool_result(
                PLAYWRIGHT_SERVER_NAME,
                "browser_snapshot",
                McpToolCallResult(
                    text=(
                        "- Page URL: https://app.example.com/form\n"
                        "- Page Title: Form\n"
                        '  - button "Submit" [ref=e1]\n'
                    )
                ),
            )
            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=BrowserLeaseManager(),
                browser_config=BrowserConfig(),
            )
            await runner.execute("browser_snapshot", {}, lease_owner="turn:t1")

            ctx = BrowserExecutionContext()
            assert runner.needs_approval("browser_click", {"ref": "e1"}, browser_context=ctx)
            ctx.grant_site_interaction_origin("https://app.example.com")

            # Standard UI on granted origin is now auto-approved
            assert not runner.needs_approval("browser_click", {"ref": "e1"}, browser_context=ctx)
            assert not runner.needs_approval(
                "browser_type", {"ref": "e1", "text": "hi"}, browser_context=ctx
            )
            # High-risk actions are NEVER covered by site grant
            for high_risk_tool in (
                "browser_evaluate",
                "browser_file_upload",
                "browser_handle_dialog",
                "browser_network_request",
            ):
                assert runner.needs_approval(high_risk_tool, {}, browser_context=ctx)
        finally:
            await db.close()
