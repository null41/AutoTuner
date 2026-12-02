import time
from collections import deque
from threading import Lock


class CommandOutbox:
    """线程安全的命令队列：停止优先，合并尚未发出的心跳。"""

    def __init__(self):
        self.lock = Lock()
        self.pending = deque()
        self.heartbeat = None

    def put(self, command):
        if not isinstance(command, str):
            raise TypeError("命令必须是字符串")
        if any(char in command for char in "\r\n\0"):
            raise ValueError("命令不能包含换行或空字符")
        fields = command.split(",")
        if len(fields) < 3 or fields[0] != "T3":
            raise ValueError("命令必须使用 T3 协议")
        data = (command + "\n").encode("ascii")
        if len(data) > 224:
            raise ValueError("命令过长：最多 224 字节（包含换行）")
        operation = fields[1]
        item = (time.monotonic(), operation, data)
        with self.lock:
            if operation in {"STOP", "RELEASE", "HELLO"}:
                self.pending.clear()
                self.heartbeat = None
                self.pending.append(item)
            elif operation == "BEAT":
                self.heartbeat = item
            else:
                if len(self.pending) >= 8:
                    raise RuntimeError("发送队列已满，请等待通信恢复")
                self.pending.append(item)

    def take(self):
        with self.lock:
            if self.pending and self.pending[0][1] in {"STOP", "RELEASE", "HELLO"}:
                item = self.pending.popleft()
            elif self.heartbeat is not None:
                item, self.heartbeat = self.heartbeat, None
            elif self.pending:
                item = self.pending.popleft()
            else:
                return None
        created, operation, data = item
        if time.monotonic() - created > 0.75 and operation not in {"STOP", "RELEASE"}:
            raise RuntimeError("命令等待过久，已取消发送，请重新连接")
        return data


class DeadlinePort:
    """为 PROS 读取循环增加截止时间，避免不完整回复导致无限等待。"""

    def __init__(self, port):
        self.port = port
        self.deadline = None

    def __getattr__(self, name):
        return getattr(self.port, name)

    def read(self, size=0):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError("手柄 FIFO 回复超时")
        if self.deadline is None or size <= 0:
            return self.port.read(size)
        # 串口一次 read(n) 可能不足 n 字节。PROS 的包解析器需要完整字段，
        # 因此在同一个截止时间内拼接分批到达的内容，不重新发送请求。
        data = bytearray()
        while len(data) < size:
            if time.monotonic() >= self.deadline:
                raise TimeoutError(
                    f"手柄 FIFO 回复不完整：字段需要 {size} 字节，收到 {len(data)} 字节"
                )
            part = self.port.read(size - len(data))
            data.extend(part)
        return bytes(data)


class WirelessFifo:
    """通过手柄系统端口交换用户串口数据；写入回复也可能携带 stdout。"""

    CHANNEL = 1
    RESPONSE_TIMEOUT = 0.8
    POLL_INTERVAL_MS = 20
    WRITE_CHUNK_SIZE = 15
    WRITE_INTERVAL = 0.05

    def __init__(self, device):
        self.device = device
        self.port = DeadlinePort(device.port)
        device.port = self.port

    def exchange(self, channel, data=b"", operation=None, timeout=None):
        # 第二个字节是本次附带的写入字节数，不是希望读取的字节数。
        # 纯轮询没有写入内容，必须为 0；否则会声明并不存在的输入数据。
        length = len(data)
        timeout = self.RESPONSE_TIMEOUT if timeout is None else timeout
        if operation is None and data:
            fields = data.decode("ascii", errors="replace").strip().split(",")
            operation = "发送 " + (fields[1] if len(fields) > 1 else "命令")
        operation = operation or "读取 FIFO"
        self.port.deadline = time.monotonic() + timeout
        try:
            # PROS 负责封包、CRC 和 NACK 检查，禁止忽略设备拒绝。
            reply = bytes(self.device._txrx_ext_packet(
                0x27, bytes((channel, length)) + data,
                0, check_length=False, timeout=timeout,
            ))
        except Exception as error:
            # 写入可能已经执行，只是回复丢失；自动重发 RUN 会重复启动试验。
            raise RuntimeError(
                f"{operation}失败（本包等待上限 {timeout:.2f} 秒）：{error}。"
                "已中断通信，未自动重发命令；请确认机器人停止后重新连接。"
            ) from error
        finally:
            self.port.deadline = None
        if not reply or reply[0] != channel:
            raise RuntimeError("手柄 FIFO 回复缺失或通道不匹配")
        # 原样保留零字节，它们是 COBS 数据包的分隔符。
        return reply[1:]

    def write(self, data):
        if not 1 <= len(data) <= 224:
            raise ValueError("FIFO 单次发送长度必须为 1～224 字节")
        # 一条命令分块发送完再取下一条，心跳不会插入 RUN 的中间。
        reply = bytearray()
        fields = data.decode("ascii", errors="replace").strip().split(",")
        operation = "发送 " + (fields[1] if len(fields) > 1 else "命令")
        # 分块不能把一次发送变成十几秒的阻塞；不延长 Brain 的心跳保护。
        deadline = time.monotonic() + 0.9
        for offset in range(0, len(data), self.WRITE_CHUNK_SIZE):
            if offset:
                time.sleep(self.WRITE_INTERVAL)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{operation}分块发送超过 0.9 秒，已中止且未重发")
            reply.extend(self.exchange(
                self.CHANNEL, data[offset:offset + self.WRITE_CHUNK_SIZE],
                operation=operation, timeout=min(self.RESPONSE_TIMEOUT, remaining),
            ))
        return bytes(reply)

    def read(self):
        return self.exchange(self.CHANNEL)


