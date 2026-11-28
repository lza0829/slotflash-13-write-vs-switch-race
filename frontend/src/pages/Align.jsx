import React, { useEffect, useState } from "react";
import { api } from "../api";

function lamp(role, color) {
  const cls = role === "现运行" ? "run" : color === "绿" ? "ok" : color === "红" ? "bad" : "";
  return (
    <span className={`slot-lamp ${cls}`}>
      <i />
      {role}/{color}
    </span>
  );
}

function bootLamp(color) {
  const cls = color === "绿" ? "ok" : color === "红" ? "bad" : color === "黄" ? "run" : "";
  return (
    <span className={`slot-lamp ${cls}`}>
      <i />
      {color}
    </span>
  );
}

export default function Align() {
  const [data, setData] = useState(null);
  const load = () => api.align().then(setData);
  useEffect(() => {
    load();
  }, []);
  if (!data) return <p className="muted">加载中…</p>;

  const slots = data.闪槽投影 || [];
  const boots = data.启动链投影 || [];
  const orders = data.写闪近单 || [];
  const cuts = data.切槽近单 || [];
  const collisions = data.写切碰撞桶 || [];
  const check = data.重放对读 || {};
  const policy = data.回退拨 || {};

  return (
    <div className="stack">
      <section className="panel">
        <h1>校验屏</h1>
        <p className="muted">把闪槽角色、启动链色、近单状态、写切碰撞桶与重放对读拉到同一屏对读。</p>
        <p className="mono">
          裁决口径：{data.裁决口径} ｜ 回退拨：{policy.mode || "—"} / {policy.hold_sec ?? "—"}s
        </p>
        <p className={check.一致 ? "cyan" : "danger"}>
          重放对读：{check.一致 ? "一致，无双账" : "存在差异，请见违例"}
          {check.不变量违例?.length ? `（违例 ${check.不变量违例.length} 条）` : ""}
        </p>
        {check.不变量违例?.length > 0 && (
          <pre className="mono danger">{JSON.stringify(check.不变量违例, null, 2)}</pre>
        )}
      </section>

      <section className="panel">
        <h2>闪槽投影（写态灯 × 现运行格）</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>槽</th>
              <th>角色灯</th>
              <th>写态</th>
              <th>板现运行</th>
            </tr>
          </thead>
          <tbody>
            {slots.map((r) => (
              <tr key={`${r.board_id}-${r.slot_key}`}>
                <td>{r.board_name}</td>
                <td>{r.slot_key}</td>
                <td>{lamp(r.role, r.boot_color)}</td>
                <td className={r.write_state === "完好" ? "cyan" : r.write_state === "空" ? "muted" : "danger"}>
                  {r.write_state}
                </td>
                <td className="cyan">{r.active_slot}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>写切碰撞桶（写闪吃切，禁止双账）</h2>
        <table className="table">
          <thead>
            <tr>
              <th>桶id</th>
              <th>板/槽</th>
              <th>写闪单</th>
              <th>切槽单</th>
              <th>口径</th>
              <th>赢家</th>
              <th>切槽裁决</th>
            </tr>
          </thead>
          <tbody>
            {collisions.length === 0 ? (
              <tr>
                <td colSpan={7} className="muted">
                  暂无碰撞
                </td>
              </tr>
            ) : (
              collisions.map((c) => (
                <tr key={c.id}>
                  <td>{c.id}</td>
                  <td>
                    #{c.board_id}/{c.slot_key}
                  </td>
                  <td>写闪#{c.flash_order_id}（{c.flash_status}）</td>
                  <td>切槽#{c.cut_order_id}</td>
                  <td>{c.policy}</td>
                  <td className="cyan">{c.winner}</td>
                  <td className="danger">{c.cut_verdict}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>启动链投影</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>启动色</th>
              <th>连败</th>
              <th>在途槽</th>
            </tr>
          </thead>
          <tbody>
            {boots.map((r) => (
              <tr key={r.board_id}>
                <td>#{r.board_id}</td>
                <td>{bootLamp(r.color)}</td>
                <td>{r.fail_streak}</td>
                <td>{r.pending_slot || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>近单（写闪 / 切槽）</h2>
        <table className="table">
          <thead>
            <tr>
              <th>类型</th>
              <th>ID</th>
              <th>板卡</th>
              <th>槽</th>
              <th>状态/裁决</th>
            </tr>
          </thead>
          <tbody>
            {orders.map((r) => (
              <tr key={`f-${r.id}`}>
                <td>写闪</td>
                <td>{r.id}</td>
                <td>#{r.board_id}</td>
                <td>{r.target_slot}</td>
                <td>{r.status}</td>
              </tr>
            ))}
            {cuts.map((r) => (
              <tr key={`c-${r.id}`}>
                <td>切槽</td>
                <td>{r.id}</td>
                <td>#{r.board_id}</td>
                <td>{r.target_slot}</td>
                <td className={r.verdict === "已拒收" ? "danger" : "cyan"}>
                  {r.verdict}
                  {r.reason ? `（${r.reason}）` : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
