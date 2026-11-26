# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Break the code on purpose and check that the tests notice. Writes docs/mutation-results.json.

Coverage says a line ran. This says a test fails when the line is wrong. Each mutation removes one guarantee from a
temporary copy of the project and names the tests that must notice. It counts as caught only if one of **those** tests fails
by its own assertion: another test that happens to fail, an error while collecting or a fixture that breaks do not count. The
named tests must pass on the unmodified copy, twice. What nothing named catches is reported as "survived", not hidden.

    python scripts/mutation_check.py           # all mutations
    python scripts/mutation_check.py --check   # only verify that every mutation applies and every named test exists
    python scripts/mutation_check.py --only "a quoted"   # run the ones whose name contains this (a|b: either), and merge the result
"""

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {
    ".venv",
    ".git",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".hypothesis",
    ".coverage",
    "out",
    "build",
    ".claude",
}
S = "src/quotedesk/"

#: (what is broken, file, old, new, the tests that must notice)
MUTATIONS = [
    ("Invisible characters stay in the text", S + "textnorm.py", 'return _ZERO_WIDTH.sub("", text)', "return text", "test_text.py::test_invisible_characters_are_removed"),
    ("A fine pitch is ignored", S + "attrs.py", "(wrong if key in EXCLUSIVE else silent).append(key)", "silent.append(key)", "test_matching.py::test_doubtful_lines_are_not_taken"),
    ("A contradicted attribute counts as fitting", S + "attrs.py", "elif have[key] not in values:", "elif False:", "test_matching.py::test_clear_lines_are_taken"),
    ("Hot-dip galvanised is read as plain zinc", S + "attrs.py", 'mats.add("zincato a caldo")', 'mats.add("zincato")', "test_text.py::test_attributes"),
    ("Two different quantities on a line: the first wins", S + "quantity.py", 'return Qty(None, "", found[0].span, 9, ["qty_conflict"])', "return found[0]", "test_text.py::test_doubtful_quantities_are_flagged"),
    ("Several quantities asked: one is taken", S + "quantity.py", 'return Qty(None, "PZ", multi.span(), 9, ["qty_multiple"])', 'return Qty(b, "PZ", multi.span(), 3)', "test_text.py::test_doubtful_quantities_are_flagged"),
    ("A box is one piece", S + "quantity.py", "return qty * pack, [f\"1 confezione = {pack} {item_unit.lower()}\"]", 'return qty, ["x"]', "test_text.py::test_unit_conversion"),
    ("Metres asked of a piece item are accepted as pieces", S + "quantity.py", 'return None, [f"unità richiesta {unit}, articolo venduto in {item_unit}"]', "return qty, []", "test_text.py::test_unit_conversion"),
    ("Hidden HTML is read", S + "mailparse.py", "        if self.hidden:\n", "        if False:\n", "test_reader.py::test_html_table_becomes_rows_and_hidden_text_is_dropped test_review.py::test_html_shapes"),
    ("An unread attachment is not reported", S + "mailparse.py", 'elif not (ctype.startswith("image/") and', 'elif False and not (ctype.startswith("image/") and', "test_reader.py::test_csv_attachment_is_read_and_other_files_are_reported test_review.py::test_unread_attachment_is_told"),
    ("An old quoted request is read again", S + "reader.py", "roles = [BODY, ATTACHMENT]\n", "roles = [BODY, ATTACHMENT, QUOTED]\n", "test_reader.py::test_quoted_old_request_is_not_read_again"),
    ("Instructions in the mail are not reported", S + "reader.py", "if _INJECTION.search(norm(x.text))] + [", "if False] + [", "test_reader.py::test_instructions_are_flagged_and_never_read"),
    ("A doubtful quantity does not stop the line", S + "graph/build.py", "why = next((QTY_WHY[f] for f in x.flags if f in QTY_WHY), \"\")", 'why = ""', "test_review.py::test_unclear_tables_are_not_accepted"),
    ("An expired draft can be approved", S + "graph/build.py", 'if today and q["totals"]["valid_until"] < today:', "if False:", "test_review.py::test_an_expired_draft_is_recalculated_not_approved test_review.py::test_refuse_reads_the_calendar"),
    ("A reopened message is closed again", S + "graph/build.py", 'if r["kind"] in (REQUEST, UNSURE) or state.get("force"):', 'if r["kind"] in (REQUEST, UNSURE):', "test_review.py::test_a_closed_message_can_be_reopened test_review.py::test_the_page_asks_for_confirmation"),
    ("Another workspace reopens the message", S + "desk.py", "WHERE id = %s AND workspace = %s AND status = 'chiuso'", "WHERE id = %s AND (workspace = %s OR true) AND status = 'chiuso'", "test_review.py::test_a_closed_message_can_be_reopened"),
    ("A pre-filled quantity counts as confirmed", S + "web.py", 'or (m["qty_why"] and form.get(f"conferma_{key}")):', 'or m["qty_why"]:', "test_audit.py::test_a_pre_filled_quantity_confirms_nothing"),
    ("A line that was no request is declined to the customer", S + "drafting.py", 'get(str(n)) or {}).get("declare")', "get(str(n)) or {})", "test_review.py::test_a_line_that_was_no_request_is_not_declared"),
    ("The model may quote a line it was not shown", S + "llm.py", "if x.role in READ_ROLES and x.n not in hostile}", "}", "test_llm.py::test_cassette_cost_and_privacy_of_the_prompt test_review.py::test_model_may_quote_only_what_it_was_shown"),
    ("A size counts as a quantity for the model", S + "llm.py", 'return "la quantità è una misura", None', "pass", "test_llm.py::test_unverified_lines_are_dropped"),
    ("The same line twice is not flagged", S + "reader.py", 'q.flags.append("repeated")', "pass", "test_reader.py::test_the_same_line_twice_is_kept_and_flagged"),
    ("An order is treated as a request", S + "reader.py", "    if _ORDER.search(both):\n", "    if False:\n", "test_reader.py::test_kind"),
    ("A forwarded request is never read", S + "reader.py", "        roles.append(FORWARDED)\n", "        pass\n", "test_reader.py::test_forwarded_needs_the_second_pass"),
    ("Two items fit: the first is taken", S + "matching.py", "        if len(fits) > 1:\n            missing", "        if False:\n            missing", "test_matching.py::test_ambiguity_names_the_attribute_that_settles_it test_matching.py::test_default_rule"),
    ("A code that contradicts its description is accepted", S + "matching.py", "        if wrong:\n            said = ", "        if False:\n            said = ", "test_matching.py::test_doubtful_lines_are_not_taken"),
    ("An item out of range is quoted", S + "matching.py", "        if not item.active:\n            return self._replaced(item, cand)\n        stray = unexplained(rest", "        stray = unexplained(rest", "test_matching.py::test_doubtful_lines_are_not_taken"),
    ("An item out of range found by its attributes is quoted", S + "matching.py", "        if not item.active:\n            return self._replaced(item, cand)\n        stray = unexplained(text", "        stray = unexplained(text", "test_matching.py::test_doubtful_lines_are_not_taken"),
    ("Unknown words are ignored", S + "matching.py", "    return list(dict.fromkeys(out))\n\n\nclass Matcher", "    return []\n\n\nclass Matcher", "test_matching.py::test_alias_rule test_matching.py::test_doubtful_lines_are_not_taken"),
    ("'2RS o ZZ' is decided for the customer", S + "matching.py", "if _ALTERNATIVE.search(norm(text)):", "if False:", "test_audit.py::test_a_choice_of_the_customer_is_named_as_such"),
    ("A near-miss code is taken as the code", S + "matching.py", "                m.status, m.reason = CONFIRM,", "                m.status, m.sku, m.reason = OK, near[0].sku,", "test_matching.py::test_doubtful_lines_are_not_taken"),
    ("A vector failure stops the search", S + "retrieval.py", "except (TimeoutError, psycopg.Error, PoolTimeout, OSError) as exc:", "except ZeroDivisionError as exc:", "test_matching.py::test_degraded_clears_when_vectors_come_back test_matching.py::test_vector_failure_falls_back_to_bm25_and_says_so"),
    ("Packs are rounded down", S + "pricing.py", "to_integral_value(ROUND_CEILING) * pack", 'to_integral_value("ROUND_FLOOR") * pack', "test_pricing.py::test_every_order_matches_the_oracle_to_the_cent test_pricing.py::test_pack_rounding_is_always_up"),
    ("Cascade discounts are added instead of chained", S + "pricing.py", "        factor *= (Decimal(100) - pct) / Decimal(100)", "        factor -= pct / Decimal(100)", "test_pricing.py::test_cascade test_pricing.py::test_every_order_matches_the_oracle_to_the_cent"),
    ("Banker's rounding", S + "pricing.py", "    return x.quantize(CENT, ROUND_HALF_UP)", '    return x.quantize(CENT, "ROUND_HALF_EVEN")', "test_pricing.py::test_every_order_matches_the_oracle_to_the_cent test_pricing.py::test_half_up_not_bankers"),
    ("The price per 100 is used per piece", S + "pricing.py", "total = r2(net * q / Decimal(item.price_per))", "total = r2(net * q)", "test_pricing.py::test_every_order_matches_the_oracle_to_the_cent test_pricing.py::test_line_by_hand"),
    ("VAT is charged to a customer with a declaration of intent", S + "pricing.py", 'rate = VAT_RATE if regime == "ordinario" else Decimal(0)', "rate = VAT_RATE", "test_pricing.py::test_every_order_matches_the_oracle_to_the_cent test_pricing.py::test_vat_regimes"),
    ("Transport is free abroad", S + "pricing.py", "goods >= FREE_TRANSPORT and zone != 6", "goods >= FREE_TRANSPORT", "test_pricing.py::test_every_order_matches_the_oracle_to_the_cent test_pricing.py::test_vat_regimes"),
    ("The margin floor is not checked", S + "pricing.py", "any(x.below_margin for x in lines) or customer is None", "customer is None", "test_pricing.py::test_margin_floor"),
    ("An unknown customer needs no manager", S + "pricing.py", "any(x.below_margin for x in lines) or customer is None", "any(x.below_margin for x in lines)", "test_pricing.py::test_unknown_customer_pays_list_and_needs_a_manager"),
    ("A model quote is not checked", S + "llm.py", "if len(norm(quote)) < 4 or norm(quote) not in cited:", "if False:", "test_llm.py::test_unverified_lines_are_dropped"),
    ("A model may add words", S + "llm.py", "    if missing or not tokens(text):", "    if False:", "test_llm.py::test_unverified_lines_are_dropped"),
    ("A model quantity need not be in its quote", S + "llm.py", "    if not re.search(rf\"(?<![\\d.]){re.escape(norm(qty))}(?![\\d])\", norm(quote)):", "    if False:", "test_llm.py::test_unverified_lines_are_dropped"),
    ("The spend cap is not checked", S + "llm.py", "        if self.spent >= self.limit:", "        if False:", "test_llm.py::test_spend_cap"),
    ("The signature goes to the model", S + "llm.py", "if x.n in shown)", "if True)", "test_llm.py::test_cassette_cost_and_privacy_of_the_prompt"),
    ("A node may use any tool", S + "runtime.py", "if tool not in PERMISSIONS.get(self.node, frozenset()):", "if False:", "test_graph.py::test_permission_list_is_closed"),
    ("The tool budget is not enforced", S + "runtime.py", 'if self.spent["tool_calls"] > self.limits.max_tool_calls:', "if False:", "test_graph.py::test_budget_counts_across_nodes"),
    ("Nodes have no time limit", S + "runtime.py", "async with asyncio.timeout(limits.node_seconds):", "if True:", "test_graph.py::test_slow_node_is_stopped"),
    ("Totals are not recomputed", S + "graph/build.py", 'raise pricing.PricingError("i totali non quadrano")', "pass", "test_graph.py::test_wrong_totals_never_reach_a_person"),
    ("A quote with open lines can be approved", S + "graph/build.py", '        if q["open"]:\n            return f"righe', '        if False:\n            return f"righe', "test_desk.py::test_open_lines_stale_draft_wrong_state_are_refused test_graph.py::test_stale_or_incomplete_decisions_come_back"),
    ("A stale draft can be approved", S + "graph/build.py", 'if decision.get("quote_hash") != q["hash"]:', "if False:", "test_desk.py::test_open_lines_stale_draft_wrong_state_are_refused test_graph.py::test_stale_or_incomplete_decisions_come_back"),
    ("An operator can approve what needs a manager", S + "graph/build.py", 'if q["totals"]["needs_manager"] and decision.get("role") != "responsabile":', "if False:", "test_desk.py::test_manager_rule test_graph.py::test_unknown_customer_needs_a_manager_and_can_be_assigned"),
    ("The graph trusts whatever decision it is given", S + "graph/build.py", "        if problem:  # never trust", "        if False:  # never trust", "test_graph.py::test_stale_or_incomplete_decisions_come_back"),
    ("The approved hash does not cover the lines", S + "graph/build.py", '            "lines": q["lines"],\n', "", "test_graph.py::test_hash_covers_lines_totals_recipient"),
    ("The outbox needs no recorded approval", S + "desk.py", "            if ok is None:\n                raise ToolDenied", "            if ok is None:\n                ok = {'actor': 'x', 'role': 'x'}\n            if False:\n                raise ToolDenied", "test_desk.py::test_nothing_goes_out_without_the_recorded_approval"),
    ("The outbox writes again after a crash", S + "desk.py", "            if done := await cur.fetchone():\n                return", "            if (done := await cur.fetchone()) and False:\n                return", "test_desk.py::test_nothing_goes_out_without_the_recorded_approval"),
    ("An old decision is applied to a new question", S + "desk.py", 'elif pending and pending["interrupt_id"] in waiting:\n                await self.graph.ainvoke(\n                    Command(resume={pending["interrupt_id"]: pending["decision"]})', 'elif pending and waiting:\n                await self.graph.ainvoke(\n                    Command(resume=pending["decision"])', "test_desk.py::test_an_answer_is_applied_to_its_own_question_only"),
    ("A run left by a dead process is never taken over", S + "desk.py", "OR (status = 'in_corso' AND lease_until < now())", "OR false", "test_crash.py::test_killed_after_the_outbox_write_but_before_the_checkpoint test_crash.py::test_killed_between_approval_and_sending"),
    ("A live run is stolen", S + "desk.py", "(status = 'in_corso' AND lease_until < now())", "status = 'in_corso'", "test_desk.py::test_expired_lease_is_taken_over_and_the_old_owner_cannot_write test_desk.py::test_heartbeat_keeps_the_lease_and_stops_work_that_lost_it"),
    ("A process that lost its run still writes the result", S + "desk.py", "updated_at = now() WHERE id = %s AND lease_owner = %s\",\n                (error", "updated_at = now() WHERE id = %s AND (lease_owner = %s OR true)\",\n                (error", "test_desk.py::test_expired_lease_is_taken_over_and_the_old_owner_cannot_write"),
    ("An operator can approve a memory rule", S + "desk.py", 'if role != "responsabile":\n            raise Refused("Solo', 'if False:\n            raise Refused("Solo', "test_desk.py::test_rule_life"),
    ("A proposed rule is already used", S + "desk.py", "AND status = 'approvata' ORDER BY id", "ORDER BY id", "test_desk.py::test_rule_life"),
    ("Contradicting rules can both be approved", S + "desk.py", "                if clash:\n", "                if False:\n", "test_desk.py::test_contradicting_rule_is_refused"),
    ("The audit hash does not cover the data", S + "db.py", "actor, action, subject, data]", "actor, action, subject, None]", "test_desk.py::test_audit_chain_detects_every_tampering"),
    ("The audit hash does not cover the actor", S + "db.py", 'isoformat(timespec="microseconds"), actor, action', 'isoformat(timespec="microseconds"), "", action', "test_desk.py::test_audit_chain_detects_every_tampering"),
    ("Audit entries can be changed", S + "sql/001_schema.sql", "  RAISE EXCEPTION 'audit is append-only';", "  RETURN NEW;", "test_desk.py::test_audit_chain_detects_every_tampering"),
    ("A wrong password enters", S + "accounts.py", "    if not row or not good:", "    if not row:", "test_desk.py::test_accounts"),
    ("An expired session still works", S + "accounts.py", "AND l.expires > now()", "", "test_desk.py::test_accounts"),
    ("A visitor can open another's run", S + "desk.py", "WHERE r.id = %s AND r.workspace = %s\",", "WHERE r.id = %s AND (r.workspace = %s OR true)\",", "test_web.py::test_visitors_cannot_see_each_other"),
    ("A visitor can open another's message", S + "web.py", "SELECT * FROM outbox WHERE id = %s AND workspace = %s\"", "SELECT * FROM outbox WHERE id = %s AND (workspace = %s OR true)\"", "test_web.py::test_visitors_cannot_see_each_other"),
    ("The body limit is off", S + "web.py", "            if size > self.limit:", "            if False:", "test_web.py::test_limits"),
    ("The stream limit is off", S + "web.py", "if streams.get(me.workspace, 0) >= 4 or", "if False or", "test_web.py::test_too_many_streams"),
    ("The stream starts over on reconnection", S + "web.py", "start = int(header) if header.isdigit() and len(header) < 18 else max(0, da)", "start = max(0, da)", "test_web.py::test_event_stream_follows_a_run_and_ends"),
    ("Scripts are allowed everywhere", S + "web.py", "script = f\"'nonce-{nonce}'\" if nonce else \"'none'\"", "script = \"'self'\"", "test_web.py::test_run_page_allows_one_script_with_a_fresh_nonce test_web.py::test_every_page_answers"),
    ("The redirect after a role change follows any referer", S + "web.py", 'return back(path if re.fullmatch(r"/[a-z/0-9-]*", path) else "/richieste")', "return back(ref)", "test_web.py::test_role_switch_and_rules test_web.py::test_bad_parameters"),
    ("An MCP tool prices what does not exist", S + "mcp_server.py", "    if customer_id and customer is None:", "    if False:", "test_tools.py::test_mcp_tools"),
    ("The eval does not count wrong answers", S + "evals.py", "                    if not right:\n                        wrong_auto.append", "                    if False:\n                        wrong_auto.append", "test_tools.py::test_evaluation_counts_errors"),
    ("The eval forgives a wrong quantity", S + "evals.py", "return Decimal(p[\"qty\"]) == want and", "return True or", "test_tools.py::test_evaluation_counts_errors"),
    ('What the parser set aside is not told', S + 'account.py', '    for note in mail.notes:\n', '    for note in []:\n', 'test_audit.py::test_h12_text_that_may_not_be_seen_is_set_aside_and_told'),
    ('A cut message is not told', S + 'account.py', '    if mail.truncated:\n', '    if False:\n', 'test_audit.py::test_h13_what_is_cut_is_told'),
    ('An unread attachment does not hold the lines', S + 'account.py', '    for name in mail.unread:\n', '    for name in []:\n', "test_audit.py::test_an_unread_attachment_holds_the_lines"),
    ('An older quoted line is taken as asked today', S + 'reader.py', 'q.flags.append("older_quote")', 'pass', 'test_graph.py::test_feedback_cycle_inside_the_reader'),
    ('The reader does not tell which text it used up', S + 'reader.py', '    reading.unread = [x.as_dict() for x in account(mail, reading, older=older)]\n', '    reading.unread = []\n', 'test_audit.py::test_c2_any_sentence_nobody_understands_holds_every_line'),
    ('A line with no words is a request line', S + 'reader.py', 'if q.code or re.search(r"\\w", q.full)]', ']', 'test_audit.py::test_c2_any_sentence_nobody_understands_holds_every_line'),
    ('Decimal dots elsewhere in the mail make no doubt', S + 'reader.py', '    if _DOT_DECIMAL.search(mail.text(tuple(roles))) or any(', '    if any(', 'test_audit.py::test_c5_a_dot_is_doubtful_next_to_decimal_dots'),
    ("'circa' is not flagged", S + 'quantity.py', '(["qty_approx"] if _APPROX.search(src) else [])', '[]', "test_text.py::test_doubtful_quantities_are_flagged"),
    ('Pieces of something sold in pairs are read as pairs', S + 'quantity.py', '        return None, ["si vende a paia: pezzi o paia?"]', '        return qty, []', 'test_audit.py::test_m7_units_are_not_guessed'),
    ('A line that may be about another one does not hold it', S + 'graph/build.py', '            if same:  #', '            if False:  #', 'test_graph.py::test_what_no_product_explains_holds_the_other_lines'),
    ('The verifier asks for no other reading', S + 'graph/build.py', 'if "reader_cycle" in d.edges else []', 'if False else []', 'test_graph.py::test_the_reader_keeps_the_reading_that_explains_more'),
    ('A second reading replaces a better first one', S + 'graph/build.py', 'cost(new) >= cost(best)', 'False', 'test_graph.py::test_the_reader_keeps_the_reading_that_explains_more'),
    ('The reader cycle has no end', S + 'graph/build.py', 'int(state.get("passes") or 0) < MAX_READS:', 'int(state.get("passes") or 0) < 9:', 'test_graph.py::test_feedback_cycle_is_bounded'),
    ('A contradicting word is covered by one that agrees', S + 'matching.py', '            if _agrees(item, alone) or any(', '            if True or any(', 'test_audit.py::test_c7_a_word_that_contradicts_is_not_covered_by_one_that_agrees'),
    ('A number the item does not have is accepted', S + 'matching.py', '            if windows and len(nums) < 2:\n                continue\n            out.append(c)\n            continue', '            continue', 'test_audit.py::test_c7_a_word_that_contradicts_is_not_covered_by_one_that_agrees'),
    ('The name of another product is explained away', S + 'matching.py', '            if c not in have and stem(c) not in stems:\n                out.append(c)\n            continue', '            continue', "test_matching.py::test_doubtful_lines_are_not_taken"),
    ("A customer's code is found inside a longer one", S + 'matching.py', '(?![a-z0-9]|[./_-][a-z0-9])", norm(text))', '", norm(text))', 'test_audit.py::test_c9_a_code_is_found_only_as_a_whole'),
    ('A half-understood answer still settles lines', S + 'answer.py', '    if ans.left:  # something else', '    if False:  # something else', 'test_audit.py::test_c11_half_an_understanding_settles_nothing'),
    ('A question is taken as an answer', S + 'answer.py', '    if "?" in piece or odd(piece) or doubtful_number(keep):', '    if False:', 'test_audit.py::test_c11_an_answer_settles_a_line_only_when_all_of_it_is_understood'),
    ('Two answers to one question: the first wins', S + 'answer.py', 'if len(pieces) > 1 or not _settle(', 'if not _settle(', "test_audit.py::test_c11_an_answer_settles_a_line_only_when_all_of_it_is_understood"),
    ('What the answer also says is not shown', S + 'graph/build.py', '        for part in said.left:\n', '        for part in []:\n', 'test_audit.py::test_c11_an_answer_settles_a_line_only_when_all_of_it_is_understood'),
    ("The model's lines are taken alone", S + 'llm.py', '        x.flags = [*x.flags, "model"]\n', '', 'test_llm.py::test_the_model_adds_candidates_and_removes_nothing test_audit.py::test_c10_the_model_removes_no_doubt_and_takes_nothing_alone'),
    ('The model clears what the rules could not read', S + 'llm.py', '        rules.unread + [{', '        [] + [{', 'test_audit.py::test_c10_the_model_removes_no_doubt_and_takes_nothing_alone'),
    ('A rule of another customer is loaded', S + 'desk.py', "WHERE workspace = %s AND customer_id = %s AND status = 'approvata' ORDER BY id", "WHERE workspace = %s AND (customer_id = %s OR true) AND status = 'approvata' ORDER BY id", 'test_audit.py::test_c9_uses_are_counted_and_other_customers_rules_are_not_loaded'),
    ('Any address may answer our question', S + 'desk.py', 'AND lower(o.recipient) = lower(%s)",', 'AND (lower(o.recipient) = lower(%s) OR true)",', 'test_audit.py::test_m8_only_the_address_we_asked_may_answer'),
    ('A message of another workspace answers our question', S + 'desk.py', 'WHERE o.id = %s AND o.workspace = %s AND o.kind = \'domanda\' "\n                "AND r.workspace = %s', 'WHERE o.id = %s AND (o.workspace = %s OR true) AND o.kind = \'domanda\' "\n                "AND (r.workspace = %s OR true)', 'test_audit.py::test_m8_only_the_address_we_asked_may_answer'),
    ('A run is retried from another workspace', S + 'desk.py', "WHERE id = %s AND workspace = %s AND status IN ('errore', 'ricevuto')", "WHERE id = %s AND (workspace = %s OR true) AND status IN ('errore', 'ricevuto')", 'test_audit.py::test_another_workspace_cannot_retry_a_run'),
    ('Two mails with one Message-ID are one', S + 'desk.py', '"" if mail.message_id else mail.date, mail.fingerprint])', '"" if mail.message_id else mail.date])', 'test_audit.py::test_h3_h4_replies_and_mails_are_told_apart_by_what_they_say'),
    ('Mail of a visitor deleted while working stays', S + 'desk.py', '            if await cur.fetchone() is None:\n                await self.saver.adelete_thread(run_id)', '            if False:\n                await self.saver.adelete_thread(run_id)', 'test_audit.py::test_m1_nothing_of_a_deleted_visitor_stays'),
    ('A quote already written is written again', S + 'graph/build.py', '        if d.find_sent is not None and (sent :=', '        if False and (sent :=', 'test_audit.py::test_h5_a_crash_and_a_new_wording_do_not_send_twice'),
    ('Nothing is checked again before sending', S + 'graph/build.py', '        if why := await stale(state, ctx):\n            ctx.notes', '        if why := "":\n            ctx.notes', 'test_audit.py::test_h6_h7_what_expired_or_changed_is_not_sent'),
    ('Nothing is checked again at the approval', S + 'graph/build.py', '        if not problem and decision["action"] == "approva":\n            problem = await stale', '        if False:\n            problem = await stale', "test_audit.py::test_h8_the_catalogue_is_checked_again_before_sending"),
    ('A changed price is sent', S + 'graph/build.py', '        if [vars(p) for p in again] != q["lines"]:', '        if False:', 'test_audit.py::test_h8_the_catalogue_is_checked_again_before_sending'),
    ('A revoked rule still counts', S + 'graph/build.py', '            if used - {r.id for r in', '            if set() - {r.id for r in', 'test_audit.py::test_c9_a_revoked_rule_stops_a_waiting_draft'),
    ('The graph does not check the expiry', S + 'graph/build.py', 'if q["totals"]["valid_until"] < today.isoformat():', 'if False:', 'test_audit.py::test_the_graph_checks_the_expiry_by_itself'),
    ('A draft without its text is sent', S + 'graph/build.py', '        if not q.get("mail"):\n', '        if False:\n', 'test_audit.py::test_h9_an_old_draft_cannot_be_sent_without_its_text'),
    ('The tool budget of a run is for its whole life', S + 'graph/build.py', '    ctx.spent["tool_calls"] = 0\n', '', "test_graph.py::test_corrections_do_not_exhaust_the_budget"),
    ('The approved hash does not cover the text', S + 'graph/build.py', '            "mail": q.get("mail"),\n', '', 'test_audit.py::test_m3_the_approved_hash_covers_the_text_that_goes_out'),
    ('A state of a newer release is processed', S + 'runtime.py', '    if v > STATE_VERSION:', '    if False:', 'test_audit.py::test_h9_migrations'),
    ('An old state is not migrated', S + 'runtime.py', '        out = MIGRATIONS[v](out)\n', '', 'test_audit.py::test_h9_migrations'),
    ('An unknown field of an old state stops the run', S + 'reader.py', '        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})', '        return cls(**d)', 'test_audit.py::test_h9_checkpoints_of_another_release'),
    ('A deleted tail of the audit log does not show', S + 'db.py', '    if (head["seq"], head["hash"]) != (n, prev) if head else n:', '    if False:', 'test_audit.py::test_m2_a_missing_tail_shows'),
    ('Our mail repeats whatever name it was given', S + 'drafting.py', '        if fine\n        and (', '        if True or (fine\n        ) and (', 'test_audit.py::test_m4_the_greeting_repeats_only_a_name'),
    ('Internal notes are printed for the customer', S + 'pricing.py', '        internal.append("righe sotto il margine minimo: serve un responsabile")', '        notes.append("righe sotto il margine minimo: serve un responsabile")', 'test_audit.py::test_m5_internal_notes_stay_inside'),
    ('The same stock is promised twice', S + 'pricing.py', '    free = max(Decimal(0), item.stock - taken)', '    free = Decimal(item.stock)', 'test_audit.py::test_m6_the_same_stock_is_not_promised_twice'),
    ('The taxable amount is not added again', S + 'graph/build.py', '            or taxable != int(Decimal(t["taxable"]) * 100)\n', '', 'test_audit.py::test_every_total_is_added_again'),
    ('The total is not added again', S + 'graph/build.py', '            or taxable + vat != int(Decimal(t["total"]) * 100)\n', '', 'test_audit.py::test_every_total_is_added_again'),
    ('A token of another session is accepted', S + 'web.py', '            or not csrf_fits(token, request.cookies.get(SID, ""))\n', '', 'test_audit.py::test_links_cannot_put_words_on_our_pages'),
    ('No CSRF check', S + 'web.py', '            not cookie\n            or not hmac.compare_digest(cookie.encode(), token.encode())\n            or not csrf_fits(token, request.cookies.get(SID, ""))\n', '            False\n', "test_web.py::test_csrf"),
    ('A link can put words on our page', S + 'web.py', 'return text if hmac.compare_digest(request.query_params.get("firma", "").encode(), sign("errore", text).encode()) else ""', 'return text', 'test_audit.py::test_links_cannot_put_words_on_our_pages'),
    ('White text is read', S + 'mailparse.py', '        return light is not None and light > 0.8 and not dark_ground', '        return False', 'test_audit.py::test_h12_text_that_may_not_be_seen_is_set_aside_and_told'),
    ('An unknown style counts as harmless', S + 'mailparse.py', '            elif not _HARMLESS.match(name):\n                return True\n', '', 'test_audit.py::test_h12_text_that_may_not_be_seen_is_set_aside_and_told'),
    ('Style sheets are not looked at', S + 'mailparse.py', '    css = _stylesheet(html[:400_000])', '    css: dict[str, str] = {}', 'test_audit.py::test_h12_text_that_may_not_be_seen_is_set_aside_and_told'),
    ('Two versions that differ are not told', S + 'mailparse.py', '        mail.notes.append("la versione HTML', '        str("la versione HTML', 'test_audit2.py::test_n11_two_versions_that_differ_in_a_word_are_told'),
    ('The eval does not count invented lines', S + 'evals.py', '                    invented += 1\n                    c["auto_wrong"] += 1\n                    wrong_auto.append(', '                    invented += 1\n                    c["auto_wrong"] += 0\n                    list(', "test_tools.py::test_evaluation_counts_errors"),
    ('The eval does not count lines taken from other mail', S + 'evals.py', '                    in_other += 1\n', '                    continue\n', "test_tools.py::test_evaluation_counts_errors"),
    ('The command line prices for an unknown customer', S + 'cli.py', '    if args.customer and customer is None:', '    if False:', 'test_audit.py::test_m10_the_command_line_does_not_price_for_an_unknown_customer'),
    ('Text nobody understood is not an open part', S + 'account.py', '            out.append(Open(x.n, text, f"non compreso: {\' / \'.join(left)}"))', '            pass', 'test_audit2.py::test_n1_n2_n3_n4_no_segment_is_accepted_in_part'),
    ('The subject is not accounted for', S + 'account.py', '        out.append(Open(0, f"oggetto: {mail.subject.strip()}", "oggetto non compreso"))', '        pass', 'test_audit.py::test_c3_the_subject_is_read'),
    ('A segment is accepted when one piece of it is closed', S + 'account.py', '        else:\n            return ""\n    return last', '    return last', 'test_audit2.py::test_n1_n2_n3_n4_no_segment_is_accepted_in_part'),
    ('A name is accepted anywhere, not after a closing', S + 'account.py', 'elif last == "closing" and (key in me.names', 'elif (key in me.names', 'test_audit2.py::test_n1_a_name_stands_only_after_a_closing'),
    ('A contact line counts outside the signature block', S + 'account.py', '        if block and contact_line(text, me):', '        if contact_line(text, me):', 'test_audit2.py::test_n1_the_signature_is_one_block_after_a_closing'),
    ('The signature block has gaps', S + 'account.py', '        block = False\n        if key_of(text) in ours:', '        if key_of(text) in ours:', 'test_audit2.py::test_n1_the_signature_is_one_block_after_a_closing'),
    ('A phone number needs no length', S + 'account.py', '        return 8 <= len(', '        return 0 <= len(', 'test_audit2.py::test_n1_a_contact_line_has_a_strict_form'),
    ('Any town is an address', S + 'account.py', '            return m["pr"].lower() in PROVINCES', '            return True', 'test_audit2.py::test_n1_a_contact_line_has_a_strict_form'),
    ('A display name may be an instruction', S + 'account.py', '    if len(parts) > 3 or not set(parts) & known or _CHANGE.search(" ".join(parts)):', '    if False:', 'test_audit2.py::test_n2_a_display_name_is_no_instruction'),
    ('A footer is accepted line by line', S + 'account.py', '        if block and n:', '        if x.role == LEGAL:', 'test_audit2.py::test_n1_n2_n3_n4_no_segment_is_accepted_in_part'),
    ('Words left over in a row are ignored', S + 'account.py', '            runs.append(run)', '            pass', 'test_audit2.py::test_n1_n2_n3_n4_no_segment_is_accepted_in_part'),
    ('The older message is not a part', S + 'account.py', '    if history:', '    if False:', 'test_audit2.py::test_the_older_message_is_a_part_of_its_own'),
    ('A part with a number may be confirmed', S + 'account.py', 'r"[\\d½¼]|\\b(?:non|', 'r"\\b(?:non|', 'test_audit2.py::test_n9_what_may_be_confirmed'),
    ("A symbol is skipped", S + "account.py", "        return True\n    if not re.search", "        return False\n    if not re.search", "test_audit2.py::test_a_symbol_is_no_decoration test_audit2.py::test_a_symbol_in_a_row_holds_the_lines"),
    ("More than is read as exactly", S + "account.py", "return bool(_COMPARED.search(t))", "return False", "test_audit2.py::test_a_symbol_in_a_row_holds_the_lines"),
    ("A symbol between lines is skipped", S + "account.py", " or odd(x.text))]", ")]", "test_audit2.py::test_n5_n13_an_answer_goes_through_the_same_function"),
    ("A symbol in a row may be confirmed", S + "account.py", '"simbolo non compreso", strict=True', '"simbolo non compreso"', "test_audit2.py::test_a_symbol_is_no_decoration"),
    ('What nobody can read may be confirmed', S + 'account.py', 'return not u.get("final") and not u.get("strict") and', 'return', 'test_audit2.py::test_n9_what_may_be_confirmed'),
    ('A change may be confirmed', S + 'account.py', ' and not _CHANGE.search(norm(u["text"]', ' and not re.search(r"^$", norm(u["text"]', 'test_audit2.py::test_n9_what_may_be_confirmed'),
    ('Our own question quoted back is all that may be quoted: anything is', S + 'answer.py', '    if not key or key in ours:\n', '    if True:\n', 'test_audit2.py::test_n5_n13_an_answer_goes_through_the_same_function'),
    ('The rest of an answer is not looked at', S + 'answer.py', '    body = "\\n".join(x.text for x in unaccounted(mail, ours))', '    body = "\\n".join(x.text for x in unaccounted(mail, ours)[:1])', 'test_audit2.py::test_n5_n13_an_answer_goes_through_the_same_function'),
    ("'riga 2' in an answer is our question 2", S + 'answer.py', '(?:(?:alla |la )?domanda )?', '(?:(?:alla |la )?(?:domanda|riga|punto) )?', 'test_audit2.py::test_n13_only_our_own_numbers_point_at_a_line'),
    ('Open parts hold nothing', S + 'graph/build.py', '    return CONTEXT_WHY if set(parts) - set((override or {}).get("parts") or []) else ""', '    return ""', 'test_audit.py::test_what_holds_a_line'),
    ('A part that comes later does not hold a decided line', S + 'graph/build.py', '    return CONTEXT_WHY if set(parts) - set((override or {}).get("parts") or []) else ""', '    return CONTEXT_WHY if parts and not (override or {}).get("parts") else ""', 'test_audit2.py::test_n9_a_part_that_comes_later_holds_again'),
    ('Confirming the parts also says that it is a request', S + 'graph/build.py', '    if reading["kind"] != REQUEST and not kind_ok:', '    if reading["kind"] != REQUEST and not kind_ok and parts:', 'test_audit.py::test_what_holds_a_line'),
    ('One confirmation stands for all', S + 'graph/build.py', 'if i not in (confirmed or []) and (', 'if not confirmed and (', 'test_audit2.py::test_n9_each_part_is_confirmed_by_itself_and_shown_in_full test_audit.py::test_what_holds_a_line'),
    ('Parts nobody read need no acknowledgement', S + 'graph/build.py', '        if open_parts != set(decision.get("ack_parts") or []):', '        if False:', 'test_audit.py::test_open_parts_must_be_acknowledged'),
    ('What cannot be read here does not stop the approval', S + 'graph/build.py', '        if any(u.get("final") for u in parts):', '        if False:', 'test_audit.py::test_open_parts_must_be_acknowledged test_audit2.py::test_n9_what_nobody_can_read_here_is_held_for_good'),
    ('A part that changes something is confirmed away', S + 'graph/build.py', '        if any(not confirmable(known[i]) for i in confirm):', '        if False:', 'test_audit2.py::test_n9_each_part_is_confirmed_by_itself_and_shown_in_full'),
    ('The hash does not cover the parts', S + 'graph/build.py', '            "parts": [part_id(u) for u in state["reading"]["unread"]],\n', '', 'test_audit2.py::test_n6_the_hash_covers_parts_holds_and_confirmations'),
    ('The hash does not cover the message', S + 'graph/build.py', '            "message": digest(state["mail"]),\n', '', 'test_audit2.py::test_n6_the_hash_covers_parts_holds_and_confirmations'),
    ('The hash does not cover the confirmations', S + 'graph/build.py', '            "confirmed": sorted(state.get("confirmed") or []),\n', '', 'test_audit2.py::test_n6_the_hash_covers_parts_holds_and_confirmations'),
    ('Words no product explains hold nothing else', S + 'graph/build.py', ' if odd else []', ' if False else []', 'test_graph.py::test_what_no_product_explains_holds_the_other_lines'),
    ('A stale page decides', S + 'desk.py', 'decision.get("page") != page_of(row, late):', 'False:', 'test_audit2.py::test_n6_a_stale_page_decides_nothing'),
    ('The page does not cover late answers', S + 'desk.py', '            sorted(late),', '            0,', 'test_audit2.py::test_n7_a_late_answer_stops_a_stale_approval'),
    ('A late answer needs no acknowledgement', S + 'desk.py', 'if not problem and action == "approva" and set(decision.get("ack_replies") or []) != set(late):', 'if False:', 'test_audit2.py::test_n7_a_late_answer_stops_a_stale_approval'),
    ('An answer between approval and sending is not seen', S + 'desk.py', '                if {r["id"] for r in await cur.fetchall()} - set(', '                if set() - set(', 'test_audit2.py::test_n7_an_answer_between_approval_and_sending_stops_it'),
    ('An answer is marked used before it is applied', S + 'desk.py', 'VALUES (%s, %s, %s, %s, %s, %s, %s, false) ON CONFLICT', 'VALUES (%s, %s, %s, %s, %s, %s, %s, true) ON CONFLICT', 'test_audit.py::test_h3_a_late_answer_is_kept_for_a_person'),
    ('An answer to an old question answers the new one', S + 'desk.py', ' and bool(row["interrupt_id"]) and parent["question"] == current', ' and bool(row["interrupt_id"])', 'test_audit2.py::test_h3_an_answer_to_an_old_question_is_not_applied_to_the_new_one'),
    ('A late answer is lost', S + 'desk.py', '            else:\n                await audit(conn, workspace, mail.sender, "risposta.fuori_tempo"', '            else:\n                await conn.execute("DELETE FROM reply WHERE id = %s", (kept["id"],))\n                await audit(conn, workspace, mail.sender, "risposta.fuori_tempo"', 'test_audit.py::test_h3_a_late_answer_is_kept_for_a_person'),
    ('Formatting is not looked at', S + 'mailparse.py', '    if odd := _odd_format(html[: MAX_CHARS * 6]):', '    if odd := []:', 'test_audit2.py::test_n10_formatting_that_may_hide_text_is_told'),
    ('Rules at a medium count as plain', S + 'mailparse.py', '    if "@" in sheets:', '    if False:', 'test_audit2.py::test_n10_formatting_that_may_hide_text_is_told'),
    ('Versions are compared by nothing', S + 'mailparse.py', '        if a != b and (in_plain or in_html):', '        if False:', 'test_audit2.py::test_n11_two_versions_that_differ_in_a_word_are_told'),
    ('Parts beyond the limit are dropped in silence', S + 'mailparse.py', '    if len(leaves) > MAX_PARTS:\n        mail.truncated = True\n', '', 'test_audit2.py::test_n12_parts_beyond_the_limit_are_told'),
    ('A number in a name explains a number', S + 'matching.py', '(?<![a-ln-wyz\\d.])\\d+(?:\\.\\d+)?(?![a-wyz\\d])|', '\\d+(?:\\.\\d+)?|', 'test_audit2.py::test_n14_no_number_or_unit_is_explained_by_a_name'),
    ("'ca' is no approximation", S + 'quantity.py', '\\bcirca\\b|\\bca\\b|', '\\bcirca\\b|\\bca\\.|', 'test_audit2.py::test_n14_no_number_or_unit_is_explained_by_a_name'),
    ("'01.000' is one", S + 'textnorm.py', '|(?<![\\w.,/-])0\\d{1,2}[.,]\\d{3}(?!\\d)', '', 'test_audit2.py::test_n14_odd_numbers_are_asked'),
    ("'1,000' is one", S + 'textnorm.py', '(?<![\\d.,])[1-9]\\d{0,2},\\d{3}(?![\\d.,])|', '', 'test_audit.py::test_c5_decimals_are_not_thousands test_audit2.py::test_n14_odd_numbers_are_asked'),
    ('The eval forgets lines that are in no row', S + 'evals.py', '            conf["in_no_row"] += len(truth) - len(pairs)\n', '', 'test_audit2.py::test_n15_the_eval_counts_what_a_confirmation_really_releases'),
    ('The eval forgets lines of other mail', S + 'evals.py', '            conf["other_mail_lines"] += len(free)', '            conf["other_mail_lines"] += 0', 'test_audit2.py::test_n15_the_eval_counts_what_a_confirmation_really_releases'),
]  # fmt: skip


def copy_project(target: Path) -> None:
    shutil.copytree(ROOT, target, ignore=lambda _d, names: [n for n in names if n in SKIP], dirs_exist_ok=True)


def run_tests(cwd: Path, tests: str) -> tuple[bool, list[str]]:
    """(everything named passed, the named tests that failed)."""
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(cwd / "src"),
    }
    named = [f"tests/{t}" for t in tests.split()]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-x", "-q", "--no-header", "-p", "no:cacheprovider", *named],
        cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )  # fmt: skip
    failed = [re.sub(r"\[.*", "", x) for x in re.findall(r"^FAILED (\S+)", done.stdout, re.M)]
    return done.returncode == 0, [x for x in failed if x in named]


def missing_tests() -> list[str]:
    """Named tests that do not exist."""
    out = []
    for name, _, _, _, tests in MUTATIONS:
        for t in tests.split():
            file, _, test = t.partition("::")
            source = ROOT / "tests" / file
            if (
                not test
                or not source.exists()
                or not re.search(rf"^(?:async )?def {test}\(", source.read_text(encoding="utf-8"), re.M)
            ):
                out.append(f"{name}: {t}")
    return out


def apply(text: str, old: str, new: str, name: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"Mutation does not apply exactly once ({text.count(old)}), fix the script: {name}")
    return text.replace(old, new, 1)


def main() -> None:
    for name, relative, old, new, _ in MUTATIONS:
        apply((ROOT / relative).read_text(encoding="utf-8"), old, new, name)
    if absent := missing_tests():
        raise SystemExit("Named tests that do not exist:\n" + "\n".join(absent))
    if "--check" in sys.argv:
        print(len(MUTATIONS), "mutations apply, and every named test exists")
        return
    only = sys.argv[sys.argv.index("--only") + 1].lower() if "--only" in sys.argv else ""
    chosen = [m for m in MUTATIONS if any(part in m[0].lower() for part in only.split("|"))]
    results = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp) / "copy"
        copy_project(work)
        everything = " ".join(dict.fromkeys(t for m in chosen for t in m[4].split()))
        for _ in range(2):  # a test that fails by itself now and then would count as a catch
            passed, failing = run_tests(work, everything)
            if not passed:
                raise SystemExit(f"The unmodified copy does not pass ({failing}), so nothing here could be trusted.")
        for name, relative, old, new, tests in chosen:
            path = work / relative
            original = path.read_text(encoding="utf-8")
            path.write_text(apply(original, old, new, name), encoding="utf-8", newline="\n")
            _, failed = run_tests(work, tests)
            path.write_text(original, encoding="utf-8", newline="\n")
            results.append(
                {
                    "bug": name,
                    "file": relative,
                    "named": tests.split(),
                    "caught": bool(failed),
                    "caught_by": failed[0] if failed else None,
                }
            )
            print("caught  " if failed else "SURVIVED", name, *failed, flush=True)
    out = ROOT / "docs" / "mutation-results.json"
    if only and out.exists():  # keep the earlier result of everything that was not run again, in the order of the list
        done = {r["bug"]: r for r in [*json.loads(out.read_text(encoding="utf-8"))["results"], *results]}
        results = [done[m[0]] for m in MUTATIONS if m[0] in done]
    summary = {
        "measured": dt.date.today().isoformat(),
        "rule": "caught only if one of the tests named for it fails",
        "bugs_injected": len(results),
        "caught": sum(r["caught"] for r in results),
        "results": results,
    }
    out.write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(summary["caught"], "of", summary["bugs_injected"])
    raise SystemExit(0 if summary["caught"] == summary["bugs_injected"] else 1)


if __name__ == "__main__":
    main()
