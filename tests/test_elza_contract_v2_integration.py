from __future__ import annotations

import asyncio
import json
import unittest


class FakeResponse:
    def __init__(self, *, response_id: str, output_text: str = "", output=None):
        self.id = response_id
        self.output_text = output_text
        self.output = list(output or [])
        self.usage = {"input_tokens": 12, "output_tokens": 7}


class ElzaContractV2IntegrationTests(unittest.TestCase):
    def test_provider_tool_provider_round_completes_with_timeout(self):
        from LS_Elza.elza_core.tools.contracts import ToolResult
        from LS_Elza.ls_adapter.runtime_bridge import (
            OpenAIResponsesAsyncProvider,
            _run_async,
            build_core_request_v2,
            execute_core_v2,
        )

        calls = []

        def create_response(model_input, instructions, provider_tools):
            calls.append({
                "input": list(model_input),
                "instructions": instructions,
                "tools": list(provider_tools),
            })
            if len(calls) == 1:
                return FakeResponse(
                    response_id="test-response-1",
                    output=[{
                        "type": "function_call",
                        "call_id": "test-call-1",
                        "name": "ls_prepare_selection",
                        "arguments": json.dumps({
                            "safe_to_execute": True,
                            "reason": "",
                            "category": "Instrumental",
                            "flags": [],
                            "exact_flags": False,
                            "any_flag": False,
                            "kind_filter": "",
                            "local_audio": "with",
                            "local_audio_extensions": ["wav"],
                            "tags": [],
                            "workspace": "",
                            "local_family": "",
                            "local_family_assigned": None,
                            "title_query": "",
                            "exact_stem_count": None,
                            "exclude_ui_types": [],
                            "anywhere_query": "",
                        }),
                    }],
                )
            return FakeResponse(
                response_id="test-response-2",
                output_text="Contract V2 integration PASS",
            )

        tool_definition = {
            "type": "function",
            "name": "ls_prepare_selection",
            "description": "Prepare a read-only selection.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        }
        request = build_core_request_v2(
            conversation_id="test-conversation",
            request_id="test-request",
            message_id="test-message",
            message="Parādi Instrumental Local WAV",
            context={
                "selected_track_id": "track-1",
                "selected_track_ids": ["track-1", "track-2"],
                "title": "Test Track",
                "workspace": "Suno",
                "main_category": "Instrumental",
                "active_tab": "library",
                "current_url": "http://127.0.0.1/test",
            },
            tool_definitions=[tool_definition],
            provider_input=[{"role": "user", "content": "Earlier"}],
            instructions="Read-only test instructions.",
            language="lv",
        )

        seen_tool_calls = []

        def legacy_handler(call):
            seen_tool_calls.append(call.tool_id)
            return ToolResult(
                call_id=call.id,
                output={"selection": call.arguments, "read_only": True},
                metadata={"test": True},
            )

        provider = OpenAIResponsesAsyncProvider(create_response=create_response)
        result = _run_async(asyncio.wait_for(
            execute_core_v2(
                request=request,
                provider=provider,
                legacy_tool_handler=legacy_handler,
                tool_definitions=[tool_definition],
            ),
            timeout=5,
        ))

        self.assertEqual([event.event_type for event in result.events][-1], "FINAL")
        self.assertEqual(result.text, "Contract V2 integration PASS")
        self.assertEqual(calls.__len__(), 2)
        self.assertEqual(seen_tool_calls, ["ls_prepare_selection"])
        self.assertEqual(calls[0]["input"][0]["content"], "Earlier")
        self.assertTrue(any(
            item.get("type") == "function_call_output"
            for item in calls[1]["input"]
            if isinstance(item, dict)
        ))
        self.assertEqual(calls[0]["instructions"], "Read-only test instructions.")
        self.assertIn("ls_prepare_selection", {
            item.get("name") for item in calls[0]["tools"]
        })


if __name__ == "__main__":
    unittest.main()
