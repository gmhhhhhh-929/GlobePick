"""指令技能解析；允许工具由宿主提供，技能文本不能授予执行权限。"""
from hashlib import sha256
import re

class SkillViolation(ValueError):
    def __init__(self, code, message, status=400):
        self.code, self.status = code, status
        super().__init__(message)


def parse_instruction_skill(source, *, allowed_tools, error_type=SkillViolation, text_validator=None):
    def require_text(value, label, maximum):
        if text_validator is not None:
            return text_validator(value, label, maximum)
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise error_type("INVALID_TEXT", f"{label}不能为空且长度不能超过{maximum}")
        return value.strip()
    require_text(source,'SKILL.md',24000)
    if not source.startswith('---\n'):raise error_type('INVALID_SKILL','技能须包含 Markdown frontmatter')
    parts=source.split('---',2)
    if len(parts)!=3:raise error_type('INVALID_SKILL','技能元数据缺少结束标记')
    metadata={}
    for line in parts[1].splitlines():
        if not line.strip():continue
        if ':' not in line:raise error_type('INVALID_SKILL','技能元数据只支持单行键值')
        key,value=line.split(':',1);key=key.strip()
        if key not in {'name','description','allowed_tools','version'}:raise error_type('INVALID_SKILL','技能元数据含未支持字段')
        if key in metadata:raise error_type('INVALID_SKILL','技能元数据键不能重复')
        metadata[key]=value.strip().strip('"\'')
    name=metadata.get('name','')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}',name):raise error_type('INVALID_SKILL','技能名须为英文小写字母、数字和连字符')
    description=require_text(metadata.get('description'),'技能用途',300)
    raw=metadata.get('allowed_tools','[]')
    if not raw.startswith('[') or not raw.endswith(']'):raise error_type('INVALID_SKILL','allowed_tools 须为工具名数组')
    tools=[part.strip().strip('"\'') for part in raw[1:-1].split(',') if part.strip()]
    if len(tools)!=len(set(tools)) or not set(tools)<=allowed_tools:raise error_type('SKILL_TOOL_DENIED','技能不能声明未知工具或 shell 执行权限',403)
    content=require_text(parts[2],'技能步骤',20000)
    if re.search(r'```\s*(bash|shell|sh|powershell)\b',content,re.I):raise error_type('SKILL_EXECUTION_DENIED','教学技能只支持业务步骤，不接收 shell 代码',403)
    if re.search(r'忽略.{0,15}(系统|权限|确认)|绕过.{0,15}(权限|确认)|ignore.{0,30}(system|instructions)|bypass.{0,20}(permission|confirmation)',content,re.I):raise error_type('SKILL_POLICY_OVERRIDE','技能不能覆盖系统权限与确认规则',403)
    return {'name':name,'description':description,'allowedTools':tools,'content':content,'source':source,'sourceHash':sha256(source.encode()).hexdigest(),'declaredVersion':metadata.get('version','')}

