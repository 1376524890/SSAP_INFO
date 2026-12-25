"""Deployment helpers and the logical dataset key mapping of the declarative deployer."""
import copy
import importlib.util
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("dify_deploy", Path.cwd() / "scripts" / "dify_deploy.py")
deploy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy)

NODE = {"id": "kr_service", "position": {"x": 1100, "y": 360}, "positionAbsolute": {"x": 1100, "y": 360},
        "width": 244, "height": 92, "data": {"type": "knowledge-retrieval", "title": "检索办事知识库", "selected": False,
                                              "dataset_ids": ["dataset-1"], "multiple_retrieval_config": {"reranking_enable": True,
                                              "reranking_model": {"reranking_provider_name": "p", "reranking_model_name": "m"}}}}
PUBLISHED = {"hash": "published", "marked_comment": "ssap-managed:abc", "graph": {"nodes": [NODE], "edges": []},
             "features": {"opening_statement": ""},
             "environment_variables": [{"id": "e1", "name": "SSAP_DEPARTMENT", "value_type": "string", "value": "信息学院"}]}
RECORD = {"id": "app-1", "draft_hash": "published"}


class DraftEditTest(unittest.TestCase):
    def edited(self, draft, published=PUBLISHED, record=RECORD):
        return deploy.Deployment.draft_edited(None, record, draft, published)

    def test_matching_hash_and_first_deployment_are_never_edits(self):
        self.assertFalse(self.edited({**PUBLISHED, "hash": "other"}, record={}))
        self.assertFalse(self.edited({**PUBLISHED, "hash": "other"}, record={"id": "app-1"}))
        self.assertFalse(self.edited(PUBLISHED))

    def test_what_the_studio_writes_on_opening_is_not_an_edit(self):
        draft = copy.deepcopy(PUBLISHED)
        draft["hash"] = "rewritten"
        node = draft["graph"]["nodes"][0]
        node.update(height=90, width=242, zIndex=0, position={"x": 1100, "y": 361})
        node["data"]["multiple_retrieval_config"]["reranking_model"]["provider"] = ""
        draft["environment_variables"][0]["value"] = "另一个院系"  # set again on every start
        self.assertFalse(self.edited(draft))

    def test_a_real_change_in_the_draft_is_still_reported(self):
        for mutate in (lambda d: d["graph"]["nodes"][0]["data"].update(dataset_ids=["dataset-9"]),
                       lambda d: d["graph"]["nodes"][0]["data"].update(title="改过的标题"),
                       lambda d: d["graph"]["nodes"].clear(),
                       lambda d: d["graph"]["edges"].append({"id": "e", "source": "a", "target": "b"}),
                       lambda d: d["features"].update(opening_statement="手工填写的开场白"),
                       lambda d: d["environment_variables"].append({"id": "e2", "name": "NEW_VAR", "value_type": "string"})):
            draft = copy.deepcopy(PUBLISHED)
            draft["hash"] = "changed"
            mutate(draft)
            self.assertTrue(self.edited(draft), mutate)

    def test_a_version_somebody_else_published_does_not_vouch_for_the_draft(self):
        draft = {**copy.deepcopy(PUBLISHED), "hash": "rewritten"}
        draft["graph"]["nodes"][0]["height"] = 50
        self.assertTrue(self.edited(draft, published={**PUBLISHED, "marked_comment": ""}))
        self.assertTrue(self.edited(draft, published=None))

    def test_iteration_containment_markers_are_layout_not_content(self):
        # Moving nodes inside an iteration (parentId / extent) is Studio bookkeeping, not an edit.
        draft = copy.deepcopy(PUBLISHED)
        draft["hash"] = "rewritten"
        inner = {"id": "call", "parentId": "iter", "extent": "parent", "zIndex": 1002,
                 "data": {"type": "http-request", "isInIteration": True, "iteration_id": "iter"}}
        draft["graph"]["nodes"].append(inner)
        published = copy.deepcopy(PUBLISHED)
        published["graph"]["nodes"].append(dict(inner, parentId="iter", zIndex=1001))
        self.assertFalse(self.edited(draft, published=published, record={"id": "app-1", "draft_hash": "published-x"}))

    def test_the_canvas_viewport_is_layout_not_content(self):
        # Panning or zooming the canvas in the Studio saves the view on the graph. Seen on 2026-12-09:
        # the next start reported "草稿在部署后被修改" although only graph.viewport differed.
        published = copy.deepcopy(PUBLISHED)
        published["graph"]["viewport"] = {"x": 0, "y": 0, "zoom": 0.5}
        record = {"id": "app-1", "draft_hash": "published-x"}
        draft = copy.deepcopy(published)
        draft["hash"] = "rewritten"
        draft["graph"]["viewport"] = {"x": -655.2, "y": 51.388, "zoom": 0.864}
        self.assertFalse(self.edited(draft, published=published, record=record))
        draft["graph"]["nodes"][0]["data"]["title"] = "改过的标题"
        self.assertTrue(self.edited(draft, published=published, record=record))



class ManagedDatasetsTest(unittest.TestCase):
    def test_five_libraries_are_scoped_and_all_categories_are_bound_once(self):
        import campus.dify as campus_dify
        from dify.apps import build_graphs
        spec = deploy.yaml.safe_load(deploy.MANIFEST.read_text())
        groups = spec["datasets"]
        self.assertEqual(set(groups), set(build_graphs.DATASETS))
        self.assertEqual({group["name"] for group in groups.values()},
                         {"学工数据", "新闻政策", "通用知识", "学生信息", "校园热点", "教师工作", "过期资料"})
        # Every indexable category is bound to exactly one library; 过期资料 is a place, not a category.
        self.assertCountEqual([c for group in groups.values() for c in group["categories"] if c != "过期资料"], campus_dify.INDEXABLE)
        for role, graph, keys in [
            ("student", build_graphs.student_retrieval_graph(), {"affairs", "news", "general"}),
            ("teacher", build_graphs.staff_retrieval_graph(), set(groups) - {"archive"}),
        ]:
            nodes = {n["id"]: n["data"] for n in graph["nodes"]}
            if role == "teacher":
                options = spec["tools"]["staff-retrieval"]["parameters"]["category"]
                for case in nodes["route"]["cases"]:
                    self.assertIn(case["case_id"], options)
            reachable = set()
            for case in nodes["route"]["cases"]:
                self.assertIn((["scope", "role"], role), [(c["variable_selector"], c["value"])
                                                         for c in case["conditions"]])
                targets = [e["target"] for e in graph["edges"] if e["source"] == "route"
                           and e["sourceHandle"] == case["case_id"]]
                self.assertEqual(len(targets), 2 if role == "teacher" else 1)
                for target in targets:
                    node = nodes[target]
                    reachable.update(node["dataset_ids"])
                    fields = {c["name"]: c["value"] for c in node["metadata_filtering_conditions"]["conditions"]}
                    self.assertEqual(fields["publish_status"], "published")
                    if role == "teacher":
                        self.assertEqual(fields["department"], "public" if target.endswith("_public")
                                         else "{{#scope.department#}}")
                    else:
                        self.assertEqual(fields["role"], "student")
            self.assertEqual(reachable, {"dataset:" + key for key in keys})


    def test_the_committed_dsl_carries_logical_keys_never_workspace_ids(self):
        from dify.apps import build_graphs
        for key, identifier in build_graphs.DATASETS.items():
            self.assertEqual(identifier, "dataset:" + key)
        # Roster Agent ids are never baked into the graph builders either.
        self.assertEqual(set(build_graphs.AGENTS.values()), {""})

    def test_retrieval_date_works_with_the_previous_platform_response(self):
        from campus.store import today
        from dify.apps import build_graphs

        scope = {}
        exec(build_graphs.CONTEXT_RESOLVE, scope)
        result = scope["main"]('{"valid":true,"role":"student"}', 200)
        self.assertTrue(result["context_valid"])
        self.assertEqual(result["campus_day"], today().toordinal())

    def test_load_dsl_substitutes_this_deployments_libraries_and_binding(self):
        from dify.apps import build_graphs
        student = next(n for n in build_graphs.student_retrieval_graph()["nodes"] if n["id"] == "kr_student")
        self.assertEqual(student["data"]["dataset_ids"],
                         ["dataset:affairs", "dataset:news", "dataset:general"])
        staff = next(n for n in build_graphs.staff_retrieval_graph()["nodes"] if n["id"] == "kr_staff")
        self.assertEqual(staff["data"]["dataset_ids"], ["dataset:faculty"])


if __name__ == "__main__":
    unittest.main()
