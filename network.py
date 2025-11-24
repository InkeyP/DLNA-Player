import socket
import netifaces
import http.server
import socketserver
import threading
import os
import re
import sys
import urllib.parse
import mimetypes
import subprocess
import shutil
import queue
from functools import partial

# 确保字幕文件的 MIME 类型被正确识别
mimetypes.add_type('text/srt', '.srt')
mimetypes.add_type('text/vtt', '.vtt')
mimetypes.add_type('text/ass', '.ass')
mimetypes.add_type('text/ssa', '.ssa')


def get_video_duration(file_path):
    """使用 ffprobe 获取视频时长（秒）"""
    try:
        cmd = ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', file_path]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return float(result.stdout.strip())
    except Exception:
        return 0.0


class RangeHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    """支持 Range 请求的 HTTP 请求处理程序，并屏蔽 ConnectionResetError"""

    # 这些属性将由 VideoServer 在创建 handler 时注入
    subtitle_file = None
    transcode_mode = False
    video_duration = 0.0

    def log_request(self, code='-', size='-'):
        """屏蔽 HTTP 访问日志，避免干扰控制台界面"""
        pass

    def end_headers(self):
        self.send_header('Accept-Ranges', 'bytes')
        super().end_headers()

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError):
            # 客户端断开连接是正常的（例如快进时），不需要打印堆栈跟踪
            pass
        except Exception as e:
            print(f"Request handler error: {e}", file=sys.stderr)

    def do_GET(self):
        """Serve a GET request."""
        # 检查是否是视频文件且开启了转码模式
        path = self.translate_path(self.path)
        is_video = False
        if os.path.isfile(path):
            ctype = self.guess_type(path)
            if ctype and ctype.startswith('video/'):
                is_video = True

        if is_video and self.transcode_mode and self.subtitle_file:
            self.serve_transcoded_video(path)
            return

        f = self.send_head()
        if f:
            try:
                self.copyfile(f, self.wfile)
            except (ConnectionResetError, BrokenPipeError):
                # 忽略客户端断开连接的错误
                pass
            finally:
                f.close()

    def serve_transcoded_video(self, path):
        """使用 ffmpeg 实时转码并烧录字幕"""
        try:
            file_len = os.path.getsize(path)

            # 解析 Range 头
            range_header = self.headers.get('Range')
            start_byte = 0

            if range_header:
                m = re.search(r'bytes=(\d+)-', range_header)
                if m:
                    start_byte = int(m.group(1))

            # 计算开始时间
            start_time = 0
            if start_byte > 0 and self.video_duration > 0:
                start_time = (start_byte / file_len) * self.video_duration

            # 构造 ffmpeg 命令
            # 注意：Windows 下字幕路径转义很麻烦，这里使用相对文件名，并设置 cwd
            video_dir = os.path.dirname(path)
            video_filename = os.path.basename(path)
            # 假设 subtitle_file 是绝对路径，我们需要获取它相对于 video_dir 的路径，或者直接只用文件名（如果它们在同一目录）
            # 为了简单，我们假设字幕和视频在同一目录（main.py 中也是这样处理的）
            sub_filename = os.path.basename(self.subtitle_file)

            # 转义字幕文件名中的特殊字符
            # ffmpeg subtitles filter filename escaping:
            # https://ffmpeg.org/ffmpeg-filters.html#subtitles-1
            # 必须转义单引号，因为我们用单引号包围了文件名
            # 另外，Windows 文件名中可能包含 [ ] 等字符，也建议转义
            escaped_sub = sub_filename.replace("'", r"\'")
            escaped_sub = escaped_sub.replace("[", r"\[").replace("]", r"\]")

            # 构造命令
            # -ss 放在 -i 前面是快速跳转（关键帧），不太精确但快
            # -ss 放在 -i 后面是精确跳转（解码），慢
            # 这里为了响应速度，放在前面
            cmd = [
                'ffmpeg',
                '-ss',
                str(start_time),
                '-i',
                video_filename,
                '-vf',
                f"subtitles='{escaped_sub}'",
                '-f',
                'matroska',  # 使用 MKV 容器，容错性好
                '-c:v',
                'libx264',
                '-preset',
                'ultrafast',  # 极速转码，降低 CPU 占用
                '-crf',
                '23',
                '-c:a',
                'copy',  # 音频直接复制，不转码
                '-',
            ]

            # 发送响应头
            self.send_response(206 if start_byte > 0 else 200)
            self.send_header("Content-Type", "video/x-matroska")
            # 欺骗客户端，返回原始文件大小，以便显示进度条和允许 Seek
            self.send_header("Content-Range", f"bytes {start_byte}-{file_len-1}/{file_len}")
            self.send_header("Content-Length", str(file_len - start_byte))
            self.end_headers()

            # 启动 ffmpeg
            # cwd 设置为视频所在目录，这样 subtitles filter 可以直接用文件名
            # 将 stderr 重定向到 sys.stderr，以便在控制台看到 ffmpeg 的报错信息
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=sys.stderr, cwd=video_dir, bufsize=10**6)

            try:
                # 管道传输
                shutil.copyfileobj(process.stdout, self.wfile)
            except (ConnectionResetError, BrokenPipeError):
                pass
            finally:
                process.terminate()
                process.wait()

        except Exception as e:
            print(f"Transcoding error: {e}")
            self.send_error(500, f"Transcoding error: {e}")

    def send_head(self):
        """Common code for GET and HEAD commands.
        This sends the response code and MIME headers.
        Return value is either a file object (which has to be copied
        to the outputfile by the caller unless the command was HEAD,
        and must be closed by the caller under all circumstances), or
        None in which case the caller has nothing further to do.
        """
        path = self.translate_path(self.path)
        f = None
        if os.path.isdir(path):
            parts = urllib.parse.urlsplit(self.path)
            if not parts.path.endswith('/'):
                # redirect browser - doing basically what apache does
                self.send_response(301)
                new_parts = (parts[0], parts[1], parts[2] + '/', parts[3], parts[4])
                new_url = urllib.parse.urlunsplit(new_parts)
                self.send_header("Location", new_url)
                self.end_headers()
                return None
            for index in "index.html", "index.htm":
                index = os.path.join(path, index)
                if os.path.exists(index):
                    path = index
                    break
            else:
                return self.list_directory(path)

        ctype = self.guess_type(path)

        try:
            f = open(path, 'rb')
        except OSError:
            self.send_error(404, "File not found")
            return None

        try:
            fs = os.fstat(f.fileno())
            file_len = fs[6]

            # 解析 Range 头
            range_header = self.headers.get('Range')
            start, end = 0, file_len - 1

            if range_header:
                m = re.search(r'bytes=(\d+)-(\d*)', range_header)
                if m:
                    start = int(m.group(1))
                    if m.group(2):
                        end = int(m.group(2))

            # 如果请求了 Range，且范围有效
            if range_header and start < file_len:
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_len}")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
                self.end_headers()

                # 移动文件指针
                f.seek(start)
                # 限制读取长度 (copyfile 会用到)
                # 注意：这里我们不能简单地限制 f，因为 copyfile 会读到 EOF
                # 我们需要一个 wrapper 或者在 copyfile 中处理
                # 为了简单起见，我们在这里只处理 seek，copyfile 会读到文件末尾
                # 如果 end < file_len - 1，我们需要限制发送的字节数
                # 但标准 SimpleHTTPRequestHandler.copyfile 是直接 copyfileobj
                # 所以我们需要自己实现发送逻辑

                try:
                    self.copy_range(f, self.wfile, start, end)
                except (ConnectionResetError, BrokenPipeError):
                    pass
                f.close()
                return None  # 已经发送完了

            # 普通请求
            self.send_response(200)
            self.send_header("Content-type", ctype)
            self.send_header("Content-Length", str(file_len))
            self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
            self.end_headers()
            return f

        except:
            f.close()
            raise

    def copy_range(self, source, output, start, end):
        """Copies a range of data from source to output with threaded pre-fetching."""
        length = end - start + 1

        # 块大小：100MB
        CHUNK_SIZE = 100 * 1024 * 1024
        # 队列大小：2。这意味着内存中最多有 2 * 100MB = 200MB 的数据。
        # 工作流程：
        # 1. 生产者线程填满队列（Chunk 1, Chunk 2）。
        # 2. 主线程取走 Chunk 1 开始发送。
        # 3. 队列出现空位，生产者线程立即开始读取 Chunk 3。
        # 4. 此时主线程正在发送 Chunk 1，实现了“发送当前数据的同时预读下一段数据”。
        read_queue = queue.Queue(maxsize=2)
        stop_event = threading.Event()

        def producer():
            remaining = length
            while remaining > 0 and not stop_event.is_set():
                read_len = min(remaining, CHUNK_SIZE)
                try:
                    data = source.read(read_len)
                    if not data:
                        break
                    read_queue.put(data)
                    remaining -= len(data)
                except Exception as e:
                    # 发生错误，放入 None 停止消费者
                    break
            read_queue.put(None)

        t = threading.Thread(target=producer, daemon=True)
        t.start()

        SEND_BUFFER_SIZE = 64 * 1024

        try:
            while True:
                data = read_queue.get()
                if data is None:
                    break

                data_len = len(data)
                mv = memoryview(data)
                offset = 0

                while offset < data_len:
                    if stop_event.is_set():
                        break

                    chunk_size = min(data_len - offset, SEND_BUFFER_SIZE)
                    try:
                        output.write(mv[offset : offset + chunk_size])
                    except (ConnectionResetError, BrokenPipeError):
                        stop_event.set()
                        return
                    offset += chunk_size

                mv.release()
                del data

        except Exception:
            stop_event.set()
            raise
        finally:
            stop_event.set()
            # 消费队列以解除生产者的阻塞，确保线程能退出
            while t.is_alive():
                while not read_queue.empty():
                    try:
                        read_queue.get_nowait()
                    except queue.Empty:
                        break
                t.join(timeout=0.1)


def get_local_ip():
    """获取本机在局域网中的IP地址"""
    # 尝试通过连接外网来确定主要的网络接口IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # 这里的IP不需要真实可达，只是为了让系统判断出路由
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        # 如果失败，回退到遍历接口
        for interface in netifaces.interfaces():
            if interface == 'lo':
                continue
            if_addresses = netifaces.ifaddresses(interface)
            if netifaces.AF_INET in if_addresses:
                for link in if_addresses[netifaces.AF_INET]:
                    ip = link['addr']
                    if not ip.startswith('127.'):
                        return ip
    return "127.0.0.1"


class VideoServer:
    def __init__(self, directory, port=0, subtitle_file=None, transcode_mode=False):
        self.directory = directory
        self.port = port
        self.subtitle_file = subtitle_file
        self.transcode_mode = transcode_mode
        self.httpd = None
        self.thread = None
        self.actual_port = 0
        self.video_duration = 0.0

    def start(self):
        # 如果开启转码模式，尝试获取视频时长（这里假设目录下只有一个视频被播放，或者我们在播放时动态获取）
        # 为了简单，我们在 main.py 中传递 duration 或者在这里不做处理，
        # 实际上 RangeHTTPRequestHandler 需要针对每个请求处理。
        # 由于我们是单文件播放器，我们可以假设 directory 下的视频就是目标视频。
        # 但更严谨的做法是在 handler 中处理。
        # 这里我们定义一个 factory 来配置 handler

        def handler_factory(*args, **kwargs):
            handler = RangeHTTPRequestHandler(*args, **kwargs)
            handler.subtitle_file = self.subtitle_file
            handler.transcode_mode = self.transcode_mode
            # 尝试获取请求文件的时长，这需要在 handler 内部做，或者我们预先获取
            # 这里我们简单地把 VideoServer 的 duration 传进去
            handler.video_duration = self.video_duration
            return handler

        handler = partial(handler_factory, directory=self.directory)

        # allow_reuse_address 允许快速重启
        socketserver.TCPServer.allow_reuse_address = True
        # 使用 ThreadingTCPServer 替代 TCPServer，支持多线程并发连接
        # 这对于视频流媒体非常重要，因为播放器可能会发起多个连接（如缓冲、获取元数据）
        self.httpd = socketserver.ThreadingTCPServer(("", self.port), handler)
        self.actual_port = self.httpd.server_address[1]

        self.thread = threading.Thread(target=self.httpd.serve_forever)
        self.thread.daemon = True
        self.thread.start()

        local_ip = get_local_ip()
        return f"http://{local_ip}:{self.actual_port}"

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
