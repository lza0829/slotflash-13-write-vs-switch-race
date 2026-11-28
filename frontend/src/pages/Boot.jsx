import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Boot() {
  const [rows, setRows] = useState([]);
  const [cuts, setCuts] = useState([]);
  const [msg, setMsg] = useState(null);

  const load = () => {
    api.boot().then(setRows);
    api.cutOrders().then(setCuts);
  };
  useEffect(() => {
    load();
  }, []);

  const doCut = (board_id, target_slot) => {
    setMsg(null);
    api
      .switchSlot({ board_id, target_slot })
      .then(load)
      .catch((e) => {
        const d = e.detail || {};
        setMsg(`切槽终局拒收（${d.reason || e.message}）：目标槽不升现运行。${d.note || ""}`);
        load();
      });
  };

  return (
    <section className="panel">
      <h1>启动链</h1>
      <p className="muted">
        写闪吃切：同槽在途写闪时切槽整笔失败（非忙线）；空槽未写满也禁切，杜绝现运行空写态。
      </p>
      {msg && <p className="danger">{msg}</p>}
      <table className="table">
        <thead>
          <tr>
            <th>板卡</th>
            <th>现运行</th>
            <th>在途槽</th>
            <th>启动色</th>
            <th>连败</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.board_id}>
              <td>{r.board_name}</td>
              <td className="cyan">{r.active_slot}</td>
              <td>{r.pending_slot || "—"}</td>
              <td>{r.color}</td>
              <td>{r.fail_streak}</td>
              <td className="row">
                <button className="btn" onClick={() => doCut(r.board_id, "A")}>
                  切 A
                </button>
                <button className="btn" onClick={() => doCut(r.board_id, "B")}>
                  切 B
                </button>
                <button
                  className="btn danger"
                  onClick={() =>
                    api.setBootColor(r.board_id, { color: "红", fail_streak: r.fail_streak + 1 }).then(load)
                  }
                >
                  打红
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2>切槽单（裁决回执）</h2>
      <table className="table">
        <thead>
          <tr>
            <th>ID</th>
            <th>板卡</th>
            <th>目标槽</th>
            <th>裁决</th>
            <th>原因</th>
            <th>seq</th>
          </tr>
        </thead>
        <tbody>
          {cuts.length === 0 ? (
            <tr>
              <td colSpan={6} className="muted">
                暂无切槽单
              </td>
            </tr>
          ) : (
            cuts.map((c) => (
              <tr key={c.id}>
                <td>{c.id}</td>
                <td>{c.board_name}</td>
                <td>{c.target_slot}</td>
                <td className={c.verdict === "已落成" ? "cyan" : c.verdict === "已拒收" ? "danger" : "muted"}>
                  {c.verdict}
                </td>
                <td>{c.reason || "—"}</td>
                <td className="mono">{c.seq}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </section>
  );
}
