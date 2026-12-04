"""Unit tests for the short tool-name scheme.

These run with no network and no OpenAPI spec: the naming function is pure, and
the properties that matter (length budget, determinism, identifier safety,
digest disambiguation) hold by construction rather than by measurement against a
particular Open WebUI version. The live measurements live in
scripts/check-tool-surface.py, which asserts the same properties against a
running server.
"""

import re

from openwebui_mcp.tool_names import (
    DEFAULT_MAX_LENGTH,
    build_mcp_names,
    max_length,
    short_name,
)

# The cap a model API enforces on a function name, once the client has prefixed
# it. Everything below is about staying under it with room to spare.
API_NAME_LIMIT = 64

# Long action with no path or method suffix to strip, so only the digest guard
# can bring it inside a budget. Used by the cut tests.
_UNSTRIPPABLE = "verify_terminal_server_configuration_credentials_probe"


class TestShortName:
    def test_strips_path_and_method_suffix(self):
        name = short_name(
            "GET",
            "/api/v1/chats/{id}",
            "get_chat_by_id_api_v1_chats__id__get",
            ["chats"],
        )
        assert name == "chats_get_chat_by_id"

    def test_group_comes_from_the_first_tag(self):
        name = short_name(
            "POST",
            "/api/v1/tasks/title/completions",
            "generate_title_api_v1_tasks_title_completions_post",
            ["tasks"],
        )
        assert name == "tasks_generate_title"

    def test_action_already_carrying_the_group_is_not_prefixed_twice(self):
        name = short_name(
            "POST",
            "/api/v1/chats/new",
            "create_new_chat_api_v1_chats_new_post",
            ["chats"],
        )
        assert name == "chats_create_new_chat"
        assert "chats_chats" not in name

    def test_path_only_suffix_is_removed(self):
        # No trailing method in the operationId, as with several POST routes that
        # carry a literal "/update" in the path.
        name = short_name(
            "POST",
            "/api/v1/chats/{id}/update",
            "update_chat_by_id_api_v1_chats__id__update",
            ["chats"],
        )
        assert name == "chats_update_chat_by_id"

    def test_method_only_suffix_is_removed(self):
        name = short_name(
            "DELETE",
            "/api/v1/chats/",
            "delete_all_user_chats_api_v1_chats__delete",
            ["chats"],
        )
        assert name == "chats_delete_all_user_chats"

    def test_tagless_operation_falls_back_to_misc(self):
        name = short_name(
            "GET",
            "/api/v1/models/",
            "get_all_models_api_v1_models__get",
            [],
        )
        assert name == "misc_get_all_models"

    def test_result_is_a_valid_identifier(self):
        name = short_name(
            "POST",
            "/api/v1/knowledge/file/{id}/update",
            "add_file_to_knowledge_by_id_api_v1_knowledge__id__update_post",
            ["knowledge"],
        )
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name

    def test_no_empty_or_doubled_underscores(self):
        name = short_name(
            "GET",
            "/api/v1/chats/",
            "get_session_user_chat_list_api_v1_chats",
            ["chats"],
        )
        assert "__" not in name
        assert not name.startswith("_")
        assert not name.endswith("_")

    def test_deterministic(self):
        args = (
            "GET",
            "/api/v1/chats/list",
            "get_session_user_chat_list_api_v1_chats_list_get",
            ["chats"],
        )
        assert short_name(*args) == short_name(*args)

    def test_operation_without_an_id_keeps_its_path(self):
        # Suffix stripping removes redundancy between an operationId and its
        # route. With no operationId there is nothing redundant, and stripping
        # anyway collapsed every such route toward "<group>_get".
        name = short_name("GET", "/api/v1/health/check", None, ["utils"])
        assert name == "utils_get_api_v1_health_check"
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name)

    def test_different_paths_without_ids_stay_distinguishable(self):
        first = short_name("GET", "/api/v1/health/check", None, ["utils"])
        second = short_name("GET", "/api/v1/health/deep", None, ["utils"])
        assert first != second

    def test_over_budget_name_is_cut_with_a_digest(self):
        name = short_name("POST", "/x", _UNSTRIPPABLE, ["configs"], limit=36)
        assert len(name) <= 36
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name
        # Head kept, digest appended: distinguishable from a sibling that shares
        # the head rather than truncated onto it.
        assert name.startswith("configs_verify_terminal")
        assert not _UNSTRIPPABLE.startswith("configs_")  # this case is the prefixing path

    def test_digest_is_deterministic(self):
        first = short_name("POST", "/x", _UNSTRIPPABLE, ["configs"], limit=36)
        second = short_name("POST", "/x", _UNSTRIPPABLE, ["configs"], limit=36)
        assert first == second

    def test_digest_disambiguates_a_shared_head(self):
        # Two operations whose heads collide must not produce the same name.
        first = short_name(
            "POST",
            "/x",
            "proxy_terminal_server_endpoint_alpha" + "_x" * 20,
            ["terminals"],
            limit=30,
        )
        second = short_name(
            "POST",
            "/x",
            "proxy_terminal_server_endpoint_beta" + "_x" * 20,
            ["terminals"],
            limit=30,
        )
        assert first != second
        assert len(first) <= 30 and len(second) <= 30
        # Same head, different tail: the digest is what separates them.
        assert first.rsplit("_", 1)[0] == second.rsplit("_", 1)[0]

    def test_name_within_budget_gets_no_digest(self):
        name = short_name(
            "GET",
            "/api/v1/chats/{id}",
            "get_chat_by_id_api_v1_chats__id__get",
            ["chats"],
            limit=36,
        )
        assert name == "chats_get_chat_by_id"  # no "_<8 hex>" tail

    def test_default_budget_leaves_room_for_a_client_prefix(self):
        assert DEFAULT_MAX_LENGTH <= API_NAME_LIMIT - 20


class TestMaxLength:
    def test_default(self, monkeypatch):
        monkeypatch.delenv("OPENWEBUI_TOOL_NAME_MAX_LENGTH", raising=False)
        assert max_length() == DEFAULT_MAX_LENGTH

    def test_override(self, monkeypatch):
        monkeypatch.setenv("OPENWEBUI_TOOL_NAME_MAX_LENGTH", "48")
        assert max_length() == 48

    def test_clamped_to_the_api_cap(self, monkeypatch):
        monkeypatch.setenv("OPENWEBUI_TOOL_NAME_MAX_LENGTH", "500")
        assert max_length() == API_NAME_LIMIT

    def test_clamped_to_the_floor(self, monkeypatch):
        monkeypatch.setenv("OPENWEBUI_TOOL_NAME_MAX_LENGTH", "2")
        assert max_length() == 16

    def test_garbage_falls_back_to_the_default(self, monkeypatch):
        monkeypatch.setenv("OPENWEBUI_TOOL_NAME_MAX_LENGTH", "wide open")
        assert max_length() == DEFAULT_MAX_LENGTH


class _Route:
    """The four attributes build_mcp_names reads off an HTTPRoute."""

    def __init__(self, method, path, operation_id, tags):
        self.method = method
        self.path = path
        self.operation_id = operation_id
        self.tags = tags


class TestBuildMcpNames:
    def test_keys_on_operation_id(self):
        routes = [
            _Route(
                "GET",
                "/api/v1/chats/{id}",
                "get_chat_by_id_api_v1_chats__id__get",
                ["chats"],
            )
        ]
        names = build_mcp_names(routes, 36)
        assert names == {"get_chat_by_id_api_v1_chats__id__get": "chats_get_chat_by_id"}

    def test_skips_routes_without_an_operation_id(self):
        # mcp_names is looked up by operationId, so a route without one cannot
        # be renamed through this channel and must not invent a key.
        routes = [_Route("GET", "/api/v1/nothing", None, ["utils"])]
        assert build_mcp_names(routes, 36) == {}

    def test_every_value_honours_the_budget(self):
        routes = [
            _Route(
                "POST",
                "/api/v1/knowledge/external_connections/{id}/retrieve_test",
                "test_external_knowledge_retrieval_api_v1_knowledge_"
                "external_connections__id__retrieve_test",
                ["knowledge"],
            ),
            _Route(
                "GET",
                "/api/v1/chats/{id}",
                "get_chat_by_id_api_v1_chats__id__get",
                ["chats"],
            ),
        ]
        names = build_mcp_names(routes, 32)
        assert all(len(value) <= 32 for value in names.values())
        assert all(len(value) + 28 <= API_NAME_LIMIT for value in names.values())
