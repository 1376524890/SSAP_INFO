"""Shared by the Dify Code node and the platform's plan verifier."""
import json


def main(schema: str) -> dict:
    request = json.loads(schema)
    operation = request["operation"]
    if operation not in ("archive", "cleanup", "both"):
        raise ValueError("未知维护范围")
    review, retire = [], []
    for index, row in enumerate(request["items"]):
        state = row["state"]
        if state == "published" and operation != "cleanup" and row["due"]:
            review.append(index)
        if state == "archived" and operation != "archive" and row["due"]:
            review.append(index)
        if state in ("archived", "withdrawn") and row["indexed"] and operation != "archive":
            retire.append(index)
    return {"proposal": json.dumps({"review": review, "retire": retire})}
