"""per-session SSE 帧缓冲 + 多订阅者广播。

为什么需要:
  POST /chat 直接返 StreamingResponse 时, 客户端 abort (刷新 / 切 session)
  会让 generate() 协程被 cancel, 进而 agent.astream_events() 也被 cancel ——
  但一轮根因分析 turn 可能跑十几秒, 用户切走再回来本就该看到进度。
  把 SSE 连接和 agent 协程解耦：agent 跑在后台 task, 任何 HTTP 连接都只是
  buffer 的"订阅者"。

设计:
  - per-session 一个 StreamBuffer, 累积本轮 turn 已 emit 的所有 SSE chunk (str).
  - chunks 是已编码好的完整 "event: <t>\\ndata: {...}\\n\\n", 不再二次 serialize.
  - subscribers: list[asyncio.Queue] — 每个连接一个 queue, 不互相干扰.
  - stream_all(): 唯一对外的重连接口. 重放时把同 (msg_uuid, index) 的
    text_delta / reasoning_delta 折叠成完整 text / reasoning frame, 续订阅段
    仍以 raw delta 推送. 前端 reducer 按 (msg_uuid, index) 幂等 merge, 重放安全.
  - _pending_approval_chunk: 当前挂着等审批的 tool_use SSE chunk. 折叠重放时
    自动包含在 chunks 里, 不需要额外注入. (HITL 暂未启用, 保留接口字段.)

生命周期:
  - StreamBufferManager.create_for_turn(sid) — 新 turn 开始时调, 覆盖旧的.
  - buffer.set_task(task) — POST /chat 把跑 agent 的后台 task 注册进来.
  - buffer.append(chunk) — agent 跑出每一帧时调.
  - buffer.finish() — turn 结束 (done / error / cancel) 调.
  - StreamBufferManager.remove(sid) — session delete 时调, 顺便 cancel task.

关于持久化:
  - 不写库. LangGraph AsyncSqliteSaver checkpointer 在 data/checkpoints.db
    持久化每个 thread 的 graph state, turn 结束后 /sessions/{sid}/messages
    能从 checkpoint 重建, 这里 buffer 只覆盖"正在跑的这轮 turn".
  - 重启进程 = 当前 turn 数据丢光, 但 asyncio task 也跟着死了, 没有
    可恢复的执行流, 接得回来的只有 checkpoint 历史, 等于 turn 已经"以失败告终".
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import Enum

logger = logging.getLogger(__name__)


class StreamStatus(Enum):
    STREAMING = "STREAMING"
    # HITL 触发: stream task 跑完一段发现 pending interrupt 时, buffer 转入这个状态
    # 等用户 /approve. 跟 STREAMING 一样, 不 finish 不广播 None, 订阅者继续 await
    # 后续 chunks (会有审批结果 + agent 继续输出).
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETE = "COMPLETE"


# 两种"活跃中"状态: 还会有新 chunks 来, buffer 不能被新 turn 覆盖, 也不能 cancel.
_ACTIVE_STATUSES = (StreamStatus.STREAMING, StreamStatus.WAITING_APPROVAL)


def _parse_sse_frame(chunk: str) -> dict | None:
    """从 SSE chunk 字符串 ("event: <t>\\ndata: {...}\\n\\n") 解出 frame dict.

    解析失败返 None. 只在重放折叠时调用 (低频), 性能不敏感。
    本项目的 SSE 帧格式同时含 event 行 + data 行, 这里只关心 data 行的 JSON.
    """
    for line in chunk.splitlines():
        line = line.strip()
        if line.startswith("data: "):
            try:
                return json.loads(line[6:])
            except json.JSONDecodeError:
                return None
    return None


def _encode_sse(frame: dict) -> str:
    """与 routers/chat.py 的 _format_sse 保持一致——event 行 + data 行 + 空行。"""
    return f"event: {frame['type']}\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n"


# delta event type → 折叠后完整 frame 的 type
_DELTA_TO_FOLDED = {
    "text_delta": "text",
    "reasoning_delta": "reasoning",
}


def _fold_delta_for_replay(chunks: list[str]) -> list[str]:
    """把 chunks 里同 (msg_uuid, index) 的 text_delta / reasoning_delta 折叠成
    一个完整 text / reasoning frame (streaming=true).

    返回的 list 顺序: 完整 frame 出现在该 (msg_uuid, index) 第一个 delta 原本的
    位置; 其它类型 (tool_start / tool_end / model_start / done / error /
    user_prompt) 按原序穿插.

    幂等保证: 多次调用同样 chunks 输出一致; 同时支持续订阅段继续推 raw delta
    (前端会按 (msg_uuid, index) 追加到对应已 settle 的完整 frame 上).
    """
    out: list[str] = []
    # (msg_uuid, index) → 该完整 frame 在 out 里的下标 + 类型 ("text"/"reasoning")
    folded: dict[tuple[str, int], tuple[int, str]] = {}

    for chunk in chunks:
        frame = _parse_sse_frame(chunk)
        if frame is None:
            out.append(chunk)
            continue
        ftype = frame.get("type")
        if ftype in _DELTA_TO_FOLDED:
            kind = _DELTA_TO_FOLDED[ftype]
            msg_uuid = frame.get("msg_uuid") or ""
            index = int(frame.get("index", 0))
            key = (msg_uuid, index)
            text = frame.get("text", "")
            if key in folded:
                pos, _ = folded[key]
                existing = _parse_sse_frame(out[pos]) or {}
                existing["text"] = existing.get("text", "") + text
                out[pos] = _encode_sse(existing)
            else:
                merged = {
                    "type": kind,
                    "text": text,
                    "msg_uuid": msg_uuid,
                    "index": index,
                    "streaming": True,
                }
                folded[key] = (len(out), kind)
                out.append(_encode_sse(merged))
        else:
            out.append(chunk)
    return out


@dataclass
class StreamBuffer:
    """单个 session 当前 turn 的 SSE 帧缓冲. 多订阅者广播."""

    chunks: list[str] = field(default_factory=list)
    status: StreamStatus = StreamStatus.STREAMING
    _subscribers: list[asyncio.Queue[str | None]] = field(default_factory=list)
    _task: asyncio.Task | None = None
    # 当前 pending 的工具审批 chunk. tool_start(HITL) 帧来时 set, 对应 tool_end /
    # error / done 来时清. subscribe() 时若非 None 先注入, 让后到的连接也能渲
    # 审批 UI. 当前 HITL 未启用, 保留接口字段.
    _pending_approval_chunk: str | None = None
    # tool_call_id → chunk, 多个 pending (并发) 也支持.
    _pending_approval_chunks: dict[str, str] = field(default_factory=dict)
    # 这轮 turn 的用户原始 prompt — POST /chat 时 set, finish 时清.
    # 重连场景: 用户原 prompt 既不在 buffer.chunks 里 (走的是 SSE event 不是
    # user 文本), 也未必在 checkpointer 里 (写入时机晚), 不注入的话刷新页面会
    # 看不到自己刚发的那条. 用 user_prompt 字段在 resume 时补一帧.
    user_prompt: str | None = None

    def set_task(self, task: asyncio.Task) -> None:
        self._task = task

    def set_user_prompt(self, prompt: str) -> None:
        self.user_prompt = prompt

    def cancel(self) -> bool:
        """取消后台 task. 返回 True 表示真的取消了 (本来在跑)."""
        if self._task and not self._task.done():
            self._task.cancel()
            return True
        return False

    def mark_pending(self, tool_call_id: str, chunk: str) -> None:
        """记一条 pending 审批 chunk. tool_start(HITL 工具) 帧 emit 完调."""
        self._pending_approval_chunks[tool_call_id] = chunk
        self._pending_approval_chunk = chunk

    def clear_pending(self, tool_call_id: str) -> None:
        """对应 tool_end / error / done 时调, 清掉."""
        self._pending_approval_chunks.pop(tool_call_id, None)
        if not self._pending_approval_chunks:
            self._pending_approval_chunk = None
        else:
            # 仍有别的 pending, _pending_approval_chunk 任挑一个 (兼容)
            self._pending_approval_chunk = next(
                iter(self._pending_approval_chunks.values())
            )

    def append(self, chunk: str) -> None:
        """加一条 SSE chunk 并推所有订阅者. chunk 必须是完整的 "event:...\\ndata:...\\n\\n"."""
        self.chunks.append(chunk)
        for queue in self._subscribers:
            queue.put_nowait(chunk)

    def mark_waiting_approval(self, approval_chunk: str) -> None:
        """stream task 跑完一段发现 pending interrupt 时调.

        把 approval_chunk 加入 chunks (订阅者拿到) + 缓存到 _pending_approval_chunk
        (resume 时新订阅者能看到) + 状态置 WAITING_APPROVAL. **不** finish, 订阅者
        继续 await, 等 /approve 启新 task 继续 append.
        """
        self.append(approval_chunk)
        self._pending_approval_chunk = approval_chunk
        self.status = StreamStatus.WAITING_APPROVAL

    def resume_streaming(self) -> None:
        """/approve 启新 stream task 前调, 状态变回 STREAMING."""
        self.status = StreamStatus.STREAMING
        self._pending_approval_chunk = None

    def finish(self) -> None:
        """标记 turn 完成, 给所有订阅者推 None 通知收尾."""
        if self.status == StreamStatus.COMPLETE:
            return
        self.status = StreamStatus.COMPLETE
        # turn 结束所有 pending 自然失效
        self._pending_approval_chunks.clear()
        self._pending_approval_chunk = None
        for queue in self._subscribers:
            queue.put_nowait(None)

    async def stream_all(self) -> AsyncIterator[str]:
        """重连/首连用: 重放 chunks 全集 (delta 折叠) + 订阅后续新增 (raw).

        重放阶段不发 raw text_delta / reasoning_delta, 而是把同 (msg_uuid, index)
        的 delta 折叠成完整 text / reasoning frame (streaming=true) 一次性发出.
        这样:
          - 前端 reducer 按 (msg_uuid, index) 幂等: 同 id 完整 frame 覆盖, 不双份
          - 续订阅段仍以 raw delta 推, 前端按 (msg_uuid, index) 追加到对应 frame
          - 多次切走再回来, 每次拿到的都是"该 turn 至当下的完整 snapshot"

        其它类型 (tool_start / tool_end / model_start / done / error)
        按原序穿插发出, 不动. 完整 text/reasoning frame 的位置 = 该 (msg_uuid, index)
        第一个 delta 出现的位置.

        竞态点: 注册 + snapshot 在同一同步块, 不会漏不会重.
        """
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._subscribers.append(queue)
        replay = _fold_delta_for_replay(self.chunks)
        try:
            for chunk in replay:
                yield chunk
            if self.status == StreamStatus.COMPLETE:
                while not queue.empty():
                    chunk = queue.get_nowait()
                    if chunk is not None:
                        yield chunk
                return
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                yield chunk
        finally:
            try:
                self._subscribers.remove(queue)
            except ValueError:
                pass


class StreamBufferManager:
    """全局 per-session buffer 池.

    生命周期: create_for_turn (POST /chat) → 一次 turn 跑完 → buffer 留着等
    后续重连 (前端进页面 GET /resume 还能拉到完整回放); 下次 POST /chat 时
    create_for_turn 覆盖. 真正清理在 session delete 时 remove.
    """

    def __init__(self) -> None:
        self._buffers: dict[str, StreamBuffer] = {}

    def get(self, session_id: str) -> StreamBuffer | None:
        return self._buffers.get(session_id)

    def create_for_turn(self, session_id: str) -> StreamBuffer:
        """开新 turn 前调. 如果上一轮还有 buffer (理论上应已 finish), 先 cancel
        task + finish, 再覆盖."""
        old = self._buffers.get(session_id)
        if old is not None:
            if old.status in _ACTIVE_STATUSES:
                logger.warning(
                    f"StreamBuffer: overwriting still-active buffer for {session_id[:8]} (status={old.status.value})"
                )
                old.cancel()
                old.finish()
        buf = StreamBuffer()
        self._buffers[session_id] = buf
        return buf

    def is_streaming(self, session_id: str) -> bool:
        """是否还在跑 (含等审批中). 用于 SessionMeta.is_streaming 字段."""
        buf = self._buffers.get(session_id)
        return buf is not None and buf.status in _ACTIVE_STATUSES

    def remove(self, session_id: str) -> None:
        """session delete 时调. cancel + finish + 弹出."""
        buf = self._buffers.pop(session_id, None)
        if buf is None:
            return
        if buf.status in _ACTIVE_STATUSES:
            buf.cancel()
            buf.finish()


stream_buffers = StreamBufferManager()
