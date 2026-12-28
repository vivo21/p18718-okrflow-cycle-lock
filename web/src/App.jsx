import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "./api.js";

// 周期状态 → 展示标签与配色类名。
const STATUS_LABEL = {
  draft: "草稿",
  published: "已发布",
  locked: "已锁定",
};

// 可见性 → 中文标签。
const VIS_LABEL = {
  private: "私有",
  manager: "上级可见",
  department: "部门可见",
  public: "全员公开",
};

function TreeNode({ node, depth }) {
  const [open, setOpen] = useState(depth < 1);
  const hasChildren = Array.isArray(node.children) && node.children.length > 0;
  return (
    <li className="tree-node">
      <div className="node-row" style={{ paddingLeft: `${depth * 18}px` }}>
        <button
          type="button"
          className="twisty"
          onClick={() => setOpen((v) => !v)}
          disabled={!hasChildren}
          aria-label={open ? "折叠" : "展开"}
        >
          {hasChildren ? (open ? "▾" : "▸") : "·"}
        </button>
        <span className="node-title" title={node.title}>
          {node.title}
        </span>
        <span className="badge vis">{VIS_LABEL[node.visibility] || node.visibility}</span>
        <span className="metric" title="KR 权重和">
          权重 {node.weight_sum}
        </span>
        <span className="metric" title="自身完成度">
          自身 {node.self_completion}
        </span>
        <span className="metric rollup" title="对齐汇总完成度">
          汇总 {node.rollup}
        </span>
        {node.align_weight != null && (
          <span className="metric align" title="对齐权重">
            对齐 {node.align_weight}
          </span>
        )}
        <span className="owner">@{node.owner_code}</span>
      </div>
      {hasChildren && open && (
        <ul className="children">
          {node.children.map((c) => (
            <TreeNode key={c.objective_id} node={c} depth={depth + 1} />
          ))}
        </ul>
      )}
    </li>
  );
}

export default function App() {
  const [code, setCode] = useState("vowner");
  const [cycles, setCycles] = useState([]);
  const [cycleId, setCycleId] = useState(null);
  const [tree, setTree] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const loadCycles = useCallback(async () => {
    setError(null);
    try {
      const body = await apiFetch("/api/cycles", code);
      const list = body.cycles || [];
      setCycles(list);
      setCycleId((prev) => (prev != null && list.some((c) => c.cycle_id === prev) ? prev : list.length ? list[0].cycle_id : null));
    } catch (e) {
      setError(e.message);
      setCycles([]);
    }
  }, [code]);

  const loadTree = useCallback(async () => {
    if (cycleId == null) {
      setTree([]);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const body = await apiFetch(`/api/tree?cycle_id=${cycleId}`, code);
      setTree(body.tree || []);
    } catch (e) {
      setError(e.message);
      setTree([]);
    } finally {
      setLoading(false);
    }
  }, [cycleId, code]);

  useEffect(() => {
    loadCycles();
  }, [loadCycles]);

  useEffect(() => {
    loadTree();
  }, [loadTree]);

  const activeCycle = cycles.find((c) => c.cycle_id === cycleId);

  return (
    <div className="app">
      <header className="topbar">
        <h1>okrflow</h1>
        <p className="subtitle">绩效 OKR 对齐与周期锁定 · 目录树看板</p>
        <div className="controls">
          <label>
            员工码
            <input value={code} onChange={(e) => setCode(e.target.value.trim())} spellCheck={false} />
          </label>
          <label>
            周期
            <select value={cycleId ?? ""} onChange={(e) => setCycleId(Number(e.target.value))}>
              {cycles.map((c) => (
                <option key={c.cycle_id} value={c.cycle_id}>
                  {c.name}（{STATUS_LABEL[c.status] || c.status}）
                </option>
              ))}
            </select>
          </label>
          {activeCycle && (
            <span className={`badge status ${activeCycle.status}`}>
              {STATUS_LABEL[activeCycle.status] || activeCycle.status}
            </span>
          )}
        </div>
      </header>

      {error && <div className="error">加载失败：{error}</div>}

      <main>
        {loading ? (
          <div className="hint">正在加载目录树…</div>
        ) : tree.length === 0 ? (
          <div className="hint">该周期下没有对当前员工可见的目标。</div>
        ) : (
          <ul className="tree">
            {tree.map((n) => (
              <TreeNode key={n.objective_id} node={n} depth={0} />
            ))}
          </ul>
        )}
      </main>

      <footer className="foot">
        数据为合成演示（SEED=20261227）；可见性过滤与汇总完成度以后端判分口径为准。
      </footer>
    </div>
  );
}