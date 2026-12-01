import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import type { WorkspaceRequest } from './BuyerWorkspace';
import Modal from './Modal';
import ExtensionConnectorPanel from './ExtensionConnectorPanel';
import ExtensionVersionsPanel from './ExtensionVersionsPanel';
import ExtensionScriptTrial from './ExtensionScriptTrial';
import Icon from './Icon';
import './extensionsWorkspace.css';

type Kind = 'plugin' | 'skill' | 'connector' | 'agent';
type SkillScript = { id: string; entrypoint: string; description: string; examples: { input: Record<string, unknown>; expected: Record<string, unknown> }[] };
type AgentOptions = { context: 'fresh' | 'fork'; max_turns: number; timeout_seconds: number; model_profile: string; model_revision?: number | null; model_window?: string | null; model_thinking?: string | null; skills: {id: string; version: string; content_hash: string}[]; connectors: {id: string; version: string; content_hash: string}[] };
type Manifest = { agent?: AgentOptions | null; scripts?: SkillScript[]; schema_version?: number; kind: Kind; name: string; description: string; tags: string[]; body: string; tools: string[]; endpoint: string; transport: 'streamable_http' | 'stdio'; entrypoint: string; components: Manifest[] };
type Item = { id: string; version: number; revision: number; active_version: number | null; manifest: Manifest; content_hash: string; permissions: string[]; source: string; check: { static_passed: boolean; quality_score: number | null; release_ready: boolean; blockers: string[] } | null };
type LegacySkill = { id: string; version: string; title: string; description: string; body: string };
type Props = { onCreateWithAgent?: () => void; sessionId?: string; request: WorkspaceRequest; busy: boolean; onSkillsChanged: () => Promise<void> };
const kindMetadata: { key: Kind; title: string; icon: string }[] = [{ key: 'plugin', title: '插件', icon: 'extension' }, { key: 'skill', title: '技能', icon: 'leaf' }, { key: 'connector', title: '连接器', icon: 'plug' }, { key: 'agent', title: '智能体', icon: 'spark' }];
// 暂时撤下智能体入口；已有版本数据仍可随原插件保留。
const kinds = kindMetadata.filter(k => k.key !== 'agent');
const empty = (kind: Kind): Manifest => ({ kind, name: '', description: '', tags: [], body: '', tools: [], endpoint: '', transport: 'streamable_http', entrypoint: '', components: [] });
const templates: Manifest[] = [
  { ...empty('connector'), name: 'DeepWiki 公共知识库', description: '查询公开代码仓库的文档、结构与问题，无需访问令牌。', tags: ['文档', '公开'], endpoint: 'https://mcp.deepwiki.com/mcp' },
  { ...empty('skill'), name: '轻装出行', description: '按行程、重量与预算比较旅行装备。', tags: ['旅行', '选购'], body: '先确认行程、预算和收货地。按重量、容量、材质对比商品。未知参数明确标注，不推测；给出推荐理由与取舍。' },
  { ...empty('skill'), name: '送礼清单', description: '从对象、场合和预算整理有依据的礼物清单。', tags: ['送礼'], body: '先确认送礼对象、场合、预算和禁忌。只引用实际查到的商品与价格。提供不同风格的候选，说明适配理由，保留用户最后的选择权。' },
];
const permissionLabel = (p: string) => p === 'reference:read' ? '作为参考资料读取' : p === 'model:invoke' ? '调用当前会话模型' : p === 'sandbox:execute' ? '在隔离环境运行程序' : p.startsWith('network:') ? '连接 ' + p.slice(8) : p.startsWith('tool:') ? ({ product_search_tool: '查询商品', category_insight_tool: '查询品类知识', conversation_fact_lookup: '读取本次选购证据' }[p.slice(5)] ?? p) : p;

export default function ExtensionsWorkspace({ request, busy, onSkillsChanged, onCreateWithAgent }: Props) {
  const [items, setItems] = useState<Item[]>([]), [legacy, setLegacy] = useState<LegacySkill[]>([]);
  const [kind, setKind] = useState<Kind>('skill'), [market, setMarket] = useState(false), [search, setSearch] = useState('');
  const [source, setSource] = useState('all'), [sort, setSort] = useState('recent'), [category, setCategory] = useState('all'), [expanded, setExpanded] = useState(false);
  const [loading, setLoading] = useState(true), [working, setWorking] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [components, setComponents] = useState<{parent_id: string; key: string; manifest: Manifest; enabled: boolean}[]>([]);
  const [runtime, setRuntime] = useState<{ ready: boolean; reason: string } | null>(null);
  const [addOpen, setAddOpen] = useState(false), [detail, setDetail] = useState<Item | null>(null);
  const [draft, setDraft] = useState<Manifest | null>(null), [editing, setEditing] = useState<Item | null>(null), [legacyEdit, setLegacyEdit] = useState<LegacySkill | null>(null);
  const [removeTarget, setRemoveTarget] = useState<Item | null>(null);
  const [removeLegacy, setRemoveLegacy] = useState<LegacySkill | null>(null);
  useEffect(() => {
    if (kind === 'agent') setKind('skill');
    if (detail?.manifest.kind === 'agent') setDetail(null);
    if (draft?.kind === 'agent') setDraft(null);
  }, [kind, detail?.manifest.kind, draft?.kind]);
  const [evaluationTarget, setEvaluationTarget] = useState<Item | null>(null);
  const [evaluations, setEvaluations] = useState<{job_id: string; id: string; status: string; result?: {reason?: string}}[]>([]);
  const [scriptId, setScriptId] = useState(''), [scriptInput, setScriptInput] = useState('{}');
  const [scriptResult, setScriptResult] = useState<{execution_id?: string; artifacts?: {name:string;size:number}[]; status: string; stdout: string; stderr: string; cleanup_verified: boolean; elapsed_ms: number} | null>(null);
  useEffect(() => { const script = detail?.manifest.scripts?.[0]; setScriptId(script?.id ?? ''); setScriptInput(JSON.stringify(script?.examples[0]?.input ?? {}, null, 2)); setScriptResult(null); }, [detail?.id, detail?.version]);
  const drafts = useRef<Partial<Record<Kind, Manifest>>>({});
  const fileRef = useRef<HTMLInputElement>(null), generation = useRef(0), lock = useRef(false);
  const refresh = useCallback(async () => {
    const current = ++generation.current; setLoading(true);
    try {
      const data = await request('/extensions');
      if (current !== generation.current) return;
      if (!Array.isArray(data.items) || !Array.isArray(data.personal_skills)) throw new Error('扩展列表格式无效');
      setComponents((data.components ?? []) as typeof components);
      setItems(data.items as Item[]); setLegacy(data.personal_skills as LegacySkill[]);
      setEvaluations((data.evaluations ?? []) as typeof evaluations);
      setDetail(current => current ? (data.items as Item[]).find(item => item.id === current.id) ?? null : null);
      setRuntime(data.runtime as { ready: boolean; reason: string });
    } catch (e) { if (current === generation.current) setError(e instanceof Error ? e.message : '扩展暂时无法读取'); }
    finally { if (current === generation.current) setLoading(false); }
  }, [request]);
  useEffect(() => { void refresh(); return () => { generation.current++; }; }, [refresh]);
  const evaluating = evaluations.some(job => ['running','queued'].includes(job.status));
  useEffect(() => { if (!evaluating) return; const timer = window.setInterval(() => void refresh(), 15000); return () => clearInterval(timer); }, [evaluating, refresh]);
  useEffect(() => { if (draft && !editing && !legacyEdit) drafts.current[draft.kind] = structuredClone(draft); }, [draft, editing, legacyEdit]);
  const action = async (operation: () => Promise<Record<string, unknown>>, message: string) => {
    if (lock.current || busy) return;
    lock.current = true; setWorking(true); setError(''); setNotice('');
    try {
      const result = await operation();
      if (result.item && detail) setDetail(result.item as Item);
      setNotice(message); await refresh(); await onSkillsChanged();
      return true;
    } catch (e) { setError(e instanceof Error ? e.message : '操作失败，请重试'); return false; }
    finally { lock.current = false; setWorking(false); }
  };
  const openEditor = (manifest: Manifest, item: Item | null = null) => { setDraft(structuredClone(!item && !manifest.name ? drafts.current[manifest.kind] ?? manifest : manifest)); setEditing(item); setLegacyEdit(null); setAddOpen(false); setError(''); };
  const save = async (event: FormEvent) => {
    event.preventDefault(); if (!draft) return;
    const ok = legacyEdit
      ? await action(() => request('/my-skills/' + encodeURIComponent(legacyEdit.id), 'PUT', { title: draft.name, description: draft.description, body: draft.body, expected_version: legacyEdit.version }), '个人技能已更新。')
      : await action(() => request(editing ? '/extensions/' + editing.id : '/extensions', editing ? 'PUT' : 'POST', { manifest: { ...draft, tags: draft.tags.map(t => t.trim()).filter(Boolean) }, ...(editing ? { expected_revision: editing.revision } : {}) }), '已保存草稿，检查与评测通过后才能启用。');
    if (ok) { delete drafts.current[draft.kind]; setDraft(null); setLegacyEdit(null); }
  };
  const query = search.trim().toLocaleLowerCase();
  const match = (name: string, description: string, tags: string[] = []) => [name, description, ...tags].join(' ').toLocaleLowerCase().includes(query);
  const visible = items.filter(i => source !== 'plugin' && i.manifest.kind === kind && (category === 'all' || i.manifest.tags.includes(category)) && match(i.manifest.name, i.manifest.description, i.manifest.tags)).sort((a,b) => sort === 'name' ? a.manifest.name.localeCompare(b.manifest.name,'zh-CN') : 0);
  const nested = components.filter(c => source !== 'private' && c.manifest.kind === kind && (category === 'all' || c.manifest.tags.includes(category)) && match(c.manifest.name,c.manifest.description,c.manifest.tags));
  const oldSkills = kind === 'skill' && source !== 'plugin' && category === 'all' ? legacy.filter(s => match(s.title, s.description)) : [];
  const disabled = busy || working;
  return <section className={"extensions-workspace" + (expanded ? " descriptions-expanded" : "")} aria-label="扩展管理">
    <header className="extensions-heading"><div><h2>扩展管理</h2><p>管理你的插件、技能和连接器。</p></div>
      <button className="extensions-market" onClick={() => { setMarket(v => !v); setSearch(''); }}>{market ? '已安装' : '发现模板'}<Icon name="arrow" /></button></header>
    <div className="extensions-toolbar">
      <div className="extensions-tabs" role="tablist" aria-label="扩展类型">{kinds.map(k => <button key={k.key} role="tab" aria-selected={kind === k.key} onClick={() => setKind(k.key)}>{k.title}<span>{market ? templates.filter(t => t.kind === k.key).length : items.filter(i => i.manifest.kind === k.key).length + components.filter(c => c.manifest.kind === k.key).length + (k.key === 'skill' ? legacy.length : 0)}</span></button>)}</div>
      <div className="extensions-actions"><label className="extensions-search"><Icon name="search" /><input aria-label="搜索扩展" value={search} onChange={e => setSearch(e.target.value)} placeholder="搜索名称、说明或标签" /></label>
        <button className="extensions-icon-button" aria-label="刷新扩展" disabled={loading} onClick={() => void refresh()}><Icon name="refresh" /></button>
        <div className="extensions-add"><button className="extensions-primary" aria-expanded={addOpen} onClick={() => setAddOpen(v => !v)} disabled={disabled}><Icon name="plus" />添加</button>{addOpen && <div className="extensions-add-menu">{onCreateWithAgent && <button onClick={onCreateWithAgent}><Icon name="spark" />让 GlobePick 帮我创建</button>}{kinds.map(k => <button key={k.key} onClick={() => openEditor(empty(k.key))}><Icon name={k.icon} />创建{k.title}</button>)}<button onClick={() => { setAddOpen(false); fileRef.current?.click(); }}><Icon name="upload" />上传扩展 <small>ZIP / SKILL.md / JSON</small></button></div>}</div>
      </div>
    </div>
    <input ref={fileRef} type="file" accept=".zip,.md,.json,application/zip,text/markdown,application/json" hidden onChange={async e => {
      const file = e.target.files?.[0]; e.target.value = ''; if (!file) return;
      if (file.size > 10 * 1024 * 1024) { setError('压缩包不能超过 10 MiB'); return; }
      await action(async () => {
        const encoded = await new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(new Error('文件无法读取')); reader.readAsDataURL(file); });
        return request(file.name.toLowerCase().endsWith('.md') ? '/extensions/import-skill' : file.name.toLowerCase().endsWith('.json') ? '/extensions/import-json' : '/extensions/import', 'POST', { data_base64: encoded });
      }, '扩展包已检查并保存为草稿。未执行包内代码。');
    }} />
    {error && <p className="extensions-error" role="alert">{error}</p>}{notice && <p className="extensions-notice" role="status">{notice}</p>}
    <div className="extensions-filters"><label>分类<select aria-label="扩展分类" value={category} onChange={e => setCategory(e.target.value)}><option value="all">全部分类</option>{Array.from(new Set([...templates,...items.filter(i => i.manifest.kind !== 'agent').map(i => i.manifest)].flatMap(m => m.tags))).map(tag => <option key={tag}>{tag}</option>)}</select></label>{!market && <label>来源<select aria-label="扩展来源" value={source} onChange={e => setSource(e.target.value)}><option value="all">全部来源</option><option value="private">独立扩展</option><option value="plugin">来自插件</option></select></label>}<label>排序<select aria-label="扩展排序" value={sort} onChange={e => setSort(e.target.value)}><option value="recent">最近更新</option><option value="name">名称</option></select></label><button onClick={() => setExpanded(v => !v)}>{expanded ? '收起说明' : '展开说明'}</button></div>
    <div className="extensions-list-heading"><span>{market ? 'GlobePick 选购模板 · 安装为个人草稿' : '仅当前账号可用'}</span><span>{market ? '模板不代表已通过你的场景评测' : '版本与权限独立管理'}</span></div>
    {loading ? <p className="extensions-empty">正在读取扩展…</p> : market ? <div className="extensions-list">{templates.filter(t => t.kind === kind && (category === 'all' || t.tags.includes(category)) && match(t.name, t.description, t.tags)).sort((a,b) => sort === 'name' ? a.name.localeCompare(b.name,'zh-CN') : 0).map(t => <article className="extension-row" key={t.name}><span className="extension-symbol"><Icon name={kindMetadata.find(k => k.key === kind)!.icon} /></span><div className="extension-copy"><strong>{t.name}</strong><p>{t.description}</p><small>{t.tags.join(' · ')}</small></div><button onClick={() => openEditor(t)}>使用模板</button></article>)}{templates.filter(t => t.kind === kind && (category === 'all' || t.tags.includes(category)) && match(t.name, t.description, t.tags)).length === 0 && <p className="extensions-empty">这个分类还没有模板。你可以创建自己的扩展。</p>}</div>
    : <div className="extensions-list">
      {oldSkills.map(s => <article className="extension-row" key={s.id}><span className="extension-symbol"><Icon name="leaf" /></span><div className="extension-copy"><strong>{s.title}<span className="extension-status active">个人技能</span></strong><p>{s.description}</p><small>版本 {s.version} · 对话中输入 / 使用</small></div><button aria-label={'编辑 Skill：' + s.title} onClick={() => { openEditor({ ...empty('skill'), name: s.title, description: s.description, body: s.body }); setLegacyEdit(s); }}>编辑</button><button aria-label={'删除 Skill：' + s.title} disabled={disabled} onClick={() => setRemoveLegacy(s)}>删除</button></article>)}
      {visible.map(item => <article className="extension-row" key={item.id}><span className="extension-symbol"><Icon name={kindMetadata.find(k => k.key === kind)!.icon} /></span><div className="extension-copy"><strong><button className="extension-name" onClick={() => setDetail(item)}>{item.manifest.name}</button><span className={'extension-status ' + (item.active_version ? 'active' : '')}>{item.active_version === item.version ? '已启用' : item.active_version ? '有新草稿' : '草稿'}</span></strong><p>{item.manifest.description}</p><small>版本 {item.version} · {item.manifest.tags.join(' · ') || '自定义'}{item.manifest.kind === 'plugin' ? ` · ${item.manifest.components.length} 个组件` : ''}</small></div><button onClick={() => setDetail(item)}>管理<Icon name="arrow" /></button></article>)}
      {nested.map(c => <article className="extension-row" key={c.parent_id + c.key}><span className="extension-symbol"><Icon name={kindMetadata.find(k => k.key === kind)!.icon} /></span><div className="extension-copy"><strong>{c.manifest.name}<span className={'extension-status ' + (c.enabled ? 'active' : '')}>{c.enabled ? '已启用' : '未启用'}</span></strong><p>{c.manifest.description}</p><small>来自插件 · {items.find(i => i.id === c.parent_id)?.manifest.name}</small></div><button onClick={() => setDetail(items.find(i => i.id === c.parent_id) ?? null)}>管理组件</button></article>)}
      {!visible.length && !oldSkills.length && !nested.length && <div className="extensions-empty"><Icon name={kindMetadata.find(k => k.key === kind)!.icon} /><p>{query ? '没有找到匹配的扩展' : '还没有' + kindMetadata.find(k => k.key === kind)!.title}</p><button onClick={() => openEditor(empty(kind))}>创建一个<Icon name="plus" /></button></div>}
    </div>}
    {!market && runtime && <details className="extensions-runtime"><summary><Icon name="info" />隔离执行环境 · {runtime.ready ? '已就绪' : '待配置'}</summary><p>{runtime.reason}。脚本只在独立容器运行，不连接网络、不读取本机文件；试运行不会自动启用。</p><p>已有的文本技能继续按原有规则使用。</p></details>}
    {detail && detail.manifest.kind !== 'agent' && <Modal title="扩展详情" onClose={() => setDetail(null)}><div className="extension-detail"><header><span className="extension-symbol"><Icon name={kindMetadata.find(k => k.key === detail.manifest.kind)!.icon} /></span><div><h2>{detail.manifest.name}</h2><p>版本 {detail.version} · {detail.active_version ? `启用版本 ${detail.active_version}` : '尚未启用'}</p></div></header><p>{detail.manifest.description}</p>
      <div className="extension-detail-actions"><button disabled={disabled} onClick={() => openEditor(detail.manifest, detail)}>编辑草稿</button><ExtensionVersionsPanel key={detail.id} request={request} id={detail.id} revision={detail.revision} refresh={refresh} disabled={disabled} onCheck={() => action(() => request(`/extensions/${detail.id}/check`, 'POST', { expected_revision: detail.revision }), '检查已完成；质量评测状态单独展示。')} onRemove={() => setRemoveTarget(detail)} /></div>
      {!!detail.manifest.scripts?.length && <section className="extension-script-panel" aria-label="脚本试运行">
        <h3>沙箱试运行</h3><p className="extensions-help">禁网 · 256 MB 内存 · 最长 15 秒 · 结束即销毁。只传入本次计算需要的数据。</p>
        <div className="extension-script-tabs">{detail.manifest.scripts.map(script => <button key={script.id} aria-pressed={scriptId === script.id} disabled={disabled} onClick={() => { setScriptId(script.id); setScriptInput(JSON.stringify(script.examples[0]?.input ?? {}, null, 2)); setScriptResult(null); }}>{script.id}</button>)}</div>
        <label>输入 JSON<textarea aria-label="脚本输入 JSON" rows={4} maxLength={16384} value={scriptInput} disabled={disabled} onChange={e => setScriptInput(e.target.value)} /></label>
        <button className="extensions-primary" disabled={disabled || !runtime?.ready} onClick={() => void action(async () => {
          const input: unknown = JSON.parse(scriptInput); if (!input || Array.isArray(input) || typeof input !== 'object') throw new Error('输入必须是 JSON 对象');
          setScriptResult(null); const result = await request(`/extensions/${detail.id}/try-script`, 'POST', { expected_revision: detail.revision, script_id: scriptId, input });
          setScriptResult(result as typeof scriptResult); return {};
        }, '沙箱试运行已结束；质量评测与启用状态保持独立。')}>{working ? '沙箱执行中…' : '在沙箱中运行'}</button>
        {!runtime?.ready && <p className="extensions-help">{runtime?.reason}</p>}
        {error && <p role="alert" className="extensions-error">{error}</p>}
        {scriptResult && <div className="extension-script-result" role="status"><strong>{({ completed: '执行成功', failed: '脚本执行失败', timed_out: '执行超时，已终止', output_limit: '输出超限，已终止' } as Record<string, string>)[scriptResult.status] ?? scriptResult.status}</strong><small>{scriptResult.elapsed_ms} ms · {scriptResult.cleanup_verified ? '容器已销毁' : '清理待确认'}</small><pre>{scriptResult.stdout || scriptResult.stderr || '没有输出'}</pre>{scriptResult.artifacts?.map(a => <button key={a.name} onClick={async () => { try { const artifact = await request(`/extensions/${detail.id}/runs/${scriptResult.execution_id}/artifacts/${encodeURIComponent(a.name)}`); const raw = Uint8Array.from(atob(String(artifact.data_base64)), c => c.charCodeAt(0)); const url = URL.createObjectURL(new Blob([raw], {type:'application/octet-stream'})); const link = document.createElement('a'); link.href = url; link.download = a.name; link.click(); window.setTimeout(() => URL.revokeObjectURL(url),1000); } catch(e) { setError(e instanceof Error ? e.message : '下载失败'); } }}>下载 {a.name} · {Math.ceil(a.size / 1024)} KB</button>)}<p className="extensions-help">脚本输出仅供参考，不代表已通过质量评测。</p></div>}
      </section>}
      {detail.manifest.kind === 'connector' && <ExtensionConnectorPanel request={request} id={detail.id} revision={detail.revision} busy={disabled} />}
      <details className="extension-disclosure"><summary>权限与验证<span>{detail.permissions.length} 项权限</span></summary><ul className="extension-permissions">{detail.permissions.map(p => <li key={p}><Icon name="check" />{permissionLabel(p)}</li>)}</ul>
      <p className="extensions-help">{detail.check?.static_passed ? '声明检查通过' : '尚未检查'} · {detail.check?.quality_score == null ? '质量分数：未评测' : '质量分数：' + detail.check.quality_score}</p>{detail.check?.blockers?.map(b => <p className="extensions-notice" key={b}>{b}</p>)}
      </details><div className="extension-evaluation-row"><span className="extensions-help">{detail.check?.release_ready ? '已通过评测' : detail.check?.quality_score == null ? '未完成质量评测' : '质量评测未通过'}</span>{<button disabled={disabled || evaluating} onClick={() => setEvaluationTarget(detail)}>{evaluations.some(job => job.id === detail.id && ['running','queued'].includes(job.status)) ? '完整评测进行中…' : '运行完整评测'}</button>}</div>
      {evaluations.filter(job => job.id === detail.id).slice(0, 1).map(job => <p className="extensions-help" key={job.job_id}>{['running','queued'].includes(job.status) ? '正在运行安全专项与完整选购评测，可以离开页面，稍后查看结果。' : job.status === 'passed' ? '完整评测通过。' : job.result?.reason ?? '评测未通过，当前版本不能启用。'}</p>)}
      {evaluations.filter(job => job.id === detail.id).slice(0, 1).map(job => ['running','queued'].includes(job.status)
        ? <button key={job.job_id} disabled={disabled} onClick={() => void action(() => request(`/extensions/${detail.id}/evaluations/${job.job_id}/cancel`, 'POST'), '评测已停止。')}>停止评测</button>
        : <button key={job.job_id} disabled={disabled} onClick={() => void action(async () => { const report = await request(`/extensions/${detail.id}/evaluations/${job.job_id}/report`); const url = URL.createObjectURL(new Blob([String(report.html)], { type: 'text/html;charset=utf-8' })); const link = document.createElement('a'); link.href = url; link.download = String(report.filename); link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 1000); return {}; }, '评测报告已下载。')}>下载评测报告</button>)}
      {detail.manifest.components.length > 0 && <details className="extension-disclosure"><summary>包含的组件<span>{detail.manifest.components.length} 项</span></summary>{components.filter(c => c.parent_id === detail.id).map(c => <details key={c.key} className="extension-component-detail"><summary>{c.manifest.name}<small>{kindMetadata.find(k => k.key === c.manifest.kind)!.title}</small></summary><div className="extension-inline"><button disabled={disabled} onClick={() => void action(() => request(`/extensions/${detail.id}/component/copy`, 'POST', {expected_revision:detail.revision,component:c.key}), '已复制为独立草稿。')}>复制为独立扩展</button>{detail.active_version === detail.version && <button disabled={disabled} onClick={() => void action(() => request(`/extensions/${detail.id}/component`, 'POST', {expected_revision:detail.revision,component:c.key,enabled:!c.enabled}), c.enabled ? '组件已停用。' : '组件已启用。')}>{c.enabled ? '停用组件' : '启用组件'}</button>}</div>{!!c.manifest.scripts?.length && <ExtensionScriptTrial request={request} id={detail.id} revision={detail.revision} component={c.key} scripts={c.manifest.scripts} busy={disabled} />}{c.manifest.kind === 'agent' && <p className="extensions-help">智能体入口已暂停开放。</p>}{c.manifest.kind === 'connector' && <ExtensionConnectorPanel request={request} id={detail.id} revision={detail.revision} component={c.key} busy={disabled} />}</details>)}</details>}
      {detail.manifest.body && <details className="extension-disclosure"><summary>查看方法与约束</summary><pre>{detail.manifest.body}</pre></details>}
      {detail.manifest.endpoint && <p className="extension-endpoint">服务地址：{detail.manifest.endpoint}</p>}
      <footer><small>仅授权当前版本</small><button className="extensions-primary" disabled={disabled || (!detail.active_version && !detail.check?.release_ready)} onClick={() => void action(() => request(`/extensions/${detail.id}/enabled`, 'POST', { expected_revision: detail.revision, enabled: !detail.active_version, granted_permissions: detail.active_version ? [] : detail.permissions }), detail.active_version ? '扩展已停用。' : '当前版本已启用。')}>{detail.active_version ? '停用' : '同意权限并启用'}</button></footer>
    </div></Modal>}
    {evaluationTarget && <Modal title="运行完整评测" onClose={() => setEvaluationTarget(null)}><div className="extension-remove"><h2>评测「{evaluationTarget.manifest.name}」</h2><p>先运行 600 项安全专项（含 100 次容器隔离测试），再运行 600 个选购场景，包含真实模型对照和重复运行；带脚本或连接器的组件也会校验对应运行条件，会消耗模型额度，可能需要较长时间。总分至少 95、每组至少 90、不低于原有表现，且约束冲突场景全部通过后才允许启用。</p><p>默认使用 Qwen3.8-Flash；指定模型的角色会额外在该模型上执行完整矩阵，验证只读选购约束；不会自动启用或修改历史对话。</p><button onClick={() => setEvaluationTarget(null)}>取消</button><button className="extensions-primary" disabled={disabled} onClick={async () => { const ok = await action(() => request(`/extensions/${evaluationTarget.id}/evaluate`, 'POST', { expected_revision: evaluationTarget.revision }), '评测已开始。'); if (ok) setEvaluationTarget(null); }}>开始评测</button></div></Modal>}
    {removeLegacy && <Modal title="删除个人技能" onClose={() => setRemoveLegacy(null)}><div className="extension-remove"><h2>删除「{removeLegacy.title}」？</h2><p>删除后不再出现在选购菜单，历史对话保留。</p><button onClick={() => setRemoveLegacy(null)}>取消</button><button disabled={disabled} onClick={async () => { const ok = await action(() => request(`/my-skills/${encodeURIComponent(removeLegacy.id)}?expected_version=${encodeURIComponent(removeLegacy.version)}`, 'DELETE'), '个人技能已删除。'); if (ok) setRemoveLegacy(null); }}>确认删除</button></div></Modal>}
    {removeTarget && <Modal title="移除扩展" onClose={() => setRemoveTarget(null)}><div className="extension-remove"><h2>移除「{removeTarget.manifest.name}」？</h2><p>将停止它提供的全部组件。历史对话保留原样。</p><button onClick={() => setRemoveTarget(null)}>取消</button><button disabled={disabled} onClick={async () => { const ok = await action(() => request(`/extensions/${removeTarget.id}?expected_revision=${removeTarget.revision}`, 'DELETE'), '扩展已移除。'); if (ok) { setRemoveTarget(null); setDetail(null); } }}>移除</button></div></Modal>}
    {draft && draft.kind !== 'agent' && <Modal title={editing || legacyEdit ? '编辑扩展' : '创建扩展'} onClose={() => { if (!working) setDraft(null); }}><form className="extension-editor" onSubmit={save}><header><h2>{editing || legacyEdit ? '编辑' : '创建'}{kindMetadata.find(k => k.key === draft.kind)!.title}</h2><p>{legacyEdit ? '保留现有个人技能的使用方式。' : '先保存个人草稿，通过检查与评测后再启用。'}</p></header>{error && <p role="alert" className="extensions-error">{error}</p>}<fieldset disabled={disabled}>
      <label>名称<input id="personal-skill-title" required maxLength={80} value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} placeholder="给它一个容易找到的名字" /></label>
      <label>说明<input id="personal-skill-description" required maxLength={400} value={draft.description} onChange={e => setDraft({ ...draft, description: e.target.value })} placeholder="什么时候使用，能帮你完成什么" /></label>
      {draft.kind === 'skill' && <label>方法与约束<textarea id="personal-skill-body" rows={7} required maxLength={12000} value={draft.body} onChange={e => setDraft({ ...draft, body: e.target.value })} placeholder="写清步骤、需要的信息、不能做的事情和希望的输出。" /></label>}
      {draft.kind === 'connector' && draft.transport === 'streamable_http' && <><label>服务地址<input required type="url" value={draft.endpoint} onChange={e => setDraft({ ...draft, endpoint: e.target.value })} placeholder="https://example.com/mcp" /></label><p className="extensions-help">这里不填写密钥。连接与工具权限需单独验证；需要执行本地程序的连接器，请通过扩展包导入。</p></>}
      {draft.kind === 'connector' && draft.transport === 'stdio' && <p className="extensions-help">包内程序：{draft.entrypoint}。原上传文件保留，隔离环境未就绪时不能执行。</p>}
      {draft.kind === 'plugin' && <label>包含的组件<div className="extension-component-options">{items.filter(i => i.manifest.kind !== 'plugin' && i.manifest.kind !== 'agent').map(i => <label key={i.id}><input type="checkbox" checked={draft.components.some(c => c.kind === i.manifest.kind && c.name === i.manifest.name)} onChange={e => setDraft({ ...draft, components: e.target.checked ? [...draft.components, i.manifest] : draft.components.filter(c => c.kind !== i.manifest.kind || c.name !== i.manifest.name) })} />{i.manifest.name}<small>v{i.version}</small></label>)}{!items.some(i => i.manifest.kind !== 'plugin' && i.manifest.kind !== 'agent') && <p>先创建技能或连接器，再把它们组合成插件。也可以上传包含组件的 ZIP 包。</p>}</div></label>}
      {!legacyEdit && <label>标签<input maxLength={256} value={draft.tags.join('，')} onChange={e => setDraft({ ...draft, tags: e.target.value.split(/[,，]/) })} placeholder="例如：旅行，比较" /></label>}
      <footer><button type="button" onClick={() => setDraft(null)}>取消</button><button className="extensions-primary" type="submit" disabled={disabled || (draft.kind === 'plugin' && draft.components.length === 0)}>{working ? '正在保存…' : legacyEdit ? '保存技能' : '保存草稿'}</button></footer>
    </fieldset></form></Modal>}
  </section>;
}
