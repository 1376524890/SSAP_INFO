"""Deployment helpers that guard the Dify draft of an app this deployment manages.

Recorded on 2026-12-08: opening a freshly deployed workflow in the Studio saved node sizes and
positions back into its draft. The draft hash changed, nobody had edited anything, and the next
start stopped with "草稿存在外部修改".
"""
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
PUBLISHED = {"hash": "published", "marked_comment": "ssap-managed:student:abc", "graph": {"nodes": [NODE], "edges": []},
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


class ManagedDatasetsTest(unittest.TestCase):
    def test_retrieval_nodes_get_this_deployments_libraries_by_key_not_by_node_id(self):
        from dify.apps import build_graphs
        managed = {"activity": "ds-a", "policy": "ds-p", "service": "ds-s", "career": "ds-c"}
        student = next(n for n in build_graphs.student_retrieval_graph()["nodes"] if n["id"] == "kr_student")
        self.assertEqual(deploy.managed_datasets(student["data"]["dataset_ids"], managed), ["ds-a", "ds-p", "ds-s", "ds-c"])
        staff = next(n for n in build_graphs.staff_retrieval_graph()["nodes"] if n["id"] == "kr_staff")
        self.assertEqual(deploy.managed_datasets(staff["data"]["dataset_ids"], {"policy": "ds-p", "staff": "ds-t"}), ["ds-t"])


if __name__ == "__main__":
    unittest.main()
