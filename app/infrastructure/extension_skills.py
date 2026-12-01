"""将通过门禁的扩展 Skill 接到原有目录；不复制或改写历史消息。"""
from app.domain.extensions import content_hash


class ExtensionSkillStore:
    def __init__(self, legacy, extensions):
        self.legacy = legacy
        self.extensions = extensions
        self.path = legacy.path

    @staticmethod
    def _skill(component, *, body):
        manifest = component["manifest"]
        doc = {"kind": "skill", "id": "personal-" + component["id"], "version": component["version"],
               "title": manifest["name"], "description": manifest["description"], "body": manifest["body"],
               "scope": "shopping", "allowed_tools": [], "evidence": [], "expires_at": None,
               "authority": "reference_only", "source": "buyer"}
        result = {**doc, "content_hash": content_hash(doc)}
        if not body:
            result.pop("body")
        return result

    def list(self, buyer_id, *, body=False):
        return self.legacy.list(buyer_id, body=body) + [self._skill(c, body=body) for c in self.extensions.active_components(buyer_id, kind="skill")]

    def load(self, buyer_id, skill_id, version):
        if not skill_id.startswith("personal-ext-"):
            return self.legacy.load(buyer_id, skill_id, version)
        for component in self.extensions.active_components(buyer_id, kind="skill"):
            if "personal-" + component["id"] == skill_id and component["version"] == version:
                return self._skill(component, body=True)
        raise LookupError("扩展 Skill 已更新、停用或不属于当前账号")

    def save(self, *args, **kwargs):
        if str(kwargs.get("skill_id", "")).startswith("personal-ext-"):
            raise ValueError("请在扩展管理中编辑此技能，并重新评测")
        return self.legacy.save(*args, **kwargs)

    def delete(self, buyer_id, skill_id, expected_version):
        if skill_id.startswith("personal-ext-"):
            raise ValueError("请在扩展管理中停用或移除此技能")
        return self.legacy.delete(buyer_id, skill_id, expected_version)
