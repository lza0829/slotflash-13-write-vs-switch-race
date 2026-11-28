import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Orders() {
  const [rows, setRows] = useState([]);
  const [boards, setBoards] = useState([]);
  const [fws, setFws] = useState([]);
  const [boardId, setBoardId] = useState(1);
  const [slot, setSlot] = useState("B");
  const [fwId, setFwId] = useState(1);
  const [msg, setMsg] = useState(null);

  const load = () => {
    api.orders().then(setRows);
    api.boards().then((b) => {
      setBoards(b);
      if (b[0]) setBoardId(b[0].id);
    });
    api.firmwares().then((f) => {
      setFws(f);
      if (f[0]) setFwId(f[0].id);
    });
  };
  useEffect(() => {
    load();
  }, []);

  const run = (fn) => {
    setMsg(null);
    Promise.resolve(fn())
      .then(load)
      .catch((e) =>
        setMsg({
          ok: false,
          text: `终局拒收（HTTP ${e.status}）：${e.detail?.reason || e.detail?.原因码 || e.message}`,
        })
      );
  };

  return (
    <div className="stack">
      <section className="panel">
        <h1>写闪单</h1>
        <p className="muted">
          裁决口径：<b>写闪吃切</b>。现运行槽禁写；同槽在途写闪为终局拒收（非忙线）。
        </p>
        <div className="row">
          <select value={boardId} onChange={(e) => setBoardId(Number(e.target.value))}>
            {boards.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </select>
          <select value={slot} onChange={(e) => setSlot(e.target.value)}>
            <option value="A">槽 A</option>
            <option value="B">槽 B</option>
          </select>
          <select value={fwId} onChange={(e) => setFwId(Number(e.target.value))}>
            {fws.map((f) => (
              <option key={f.id} value={f.id}>
                {f.version}
              </option>
            ))}
          </select>
          <button className="btn" onClick={() => run(() => api.createOrder({ board_id: boardId, target_slot: slot, firmware_id: fwId }))}>
            开写闪
          </button>
        </div>
        {msg && <p className={msg.ok ? "muted" : "danger"}>{msg.text}</p>}
      </section>
      <section className="panel">
        <h2>单据</h2>
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板卡</th>
              <th>目标槽</th>
              <th>固件</th>
              <th>状态</th>
              <th>裁决区间</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{r.id}</td>
                <td>{r.board_name}</td>
                <td>{r.target_slot}</td>
                <td>{r.firmware_version}</td>
                <td>{r.status}</td>
                <td className="mono">
                  {r.begin_seq ?? "—"} → {r.end_seq ?? "在途"}
                </td>
                <td>
                  {r.status === "写闪中" && (
                    <div className="row">
                      <button className="btn" onClick={() => run(() => api.closeOrder(r.id, "成功"))}>
                        落成完好
                      </button>
                      <button className="btn danger" onClick={() => run(() => api.closeOrder(r.id, "失败"))}>
                        失败回滚
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
