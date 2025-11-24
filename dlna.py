import upnpclient
import logging

# 禁止 upnpclient 的部分啰嗦日志
logging.getLogger("upnpclient").setLevel(logging.WARNING)


class DLNAManager:
    def __init__(self):
        self.devices = []

    def scan(self, timeout=3):
        """扫描局域网内的 UPnP 设备"""
        # upnpclient.discover 返回的是一个列表
        try:
            self.devices = upnpclient.discover(timeout=timeout)
        except Exception as e:
            print(f"扫描出错: {e}")
            self.devices = []

        renderers = []
        for dev in self.devices:
            # 检查是否有 AVTransport 服务
            # upnpclient 将服务作为属性挂载在 device 对象上，或者在 services 列表中
            service = self._find_service(dev, 'AVTransport')
            if service:
                renderers.append(dev)
        return renderers

    def _find_service(self, device, service_name_part):
        """查找包含特定名称的服务"""
        # 直接属性访问
        if hasattr(device, service_name_part):
            return getattr(device, service_name_part)

        # 遍历 services 列表
        if hasattr(device, 'services'):
            for service in device.services:
                if service_name_part in service.service_type:
                    return service
        return None

    def play_url(self, device, url, subtitle_url=None, title="Video"):
        """在指定设备上播放 URL"""
        service = self._find_service(device, 'AVTransport')
        if not service:
            raise Exception("Device does not support AVTransport")

        # 尝试停止当前播放
        try:
            service.Stop(InstanceID=0)
        except Exception:
            pass

        metadata = ''
        if subtitle_url:
            # 确定字幕类型
            sub_type = 'srt'
            mime_type = 'text/srt'
            if subtitle_url.lower().endswith('.vtt'):
                sub_type = 'vtt'
                mime_type = 'text/vtt'
            elif subtitle_url.lower().endswith('.ass'):
                sub_type = 'ass'
                mime_type = 'text/ass'

            # 构建 DIDL-Lite 元数据
            # 包含多种厂商的字幕字段以提高兼容性
            # xmlns:pv="http://www.pv.com/pvns/" 用于松下等设备
            # xmlns:sec="http://www.sec.co.kr/" 用于三星设备
            metadata = f"""<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" xmlns:sec="http://www.sec.co.kr/" xmlns:pv="http://www.pv.com/pvns/">
<item id="0" parentID="-1" restricted="1">
<dc:title>{title}</dc:title>
<upnp:class>object.item.videoItem</upnp:class>
<res protocolInfo="http-get:*:video/*:*">{url}</res>
<res protocolInfo="http-get:*:{mime_type}:*">{subtitle_url}</res>
<res protocolInfo="http-get:*:smi/caption:*">{subtitle_url}</res>
<res protocolInfo="http-get:*:text/srt:*">{subtitle_url}</res>
<sec:CaptionInfo sec:type="{sub_type}">{subtitle_url}</sec:CaptionInfo>
<sec:CaptionInfoEx sec:type="{sub_type}">{subtitle_url}</sec:CaptionInfoEx>
<pv:subtitleFileUri>{subtitle_url}</pv:subtitleFileUri>
</item>
</DIDL-Lite>"""
            # 移除换行符，有些设备可能不喜欢
            metadata = metadata.replace('\n', '')

        # 设置 URI
        # InstanceID 通常为 0
        service.SetAVTransportURI(InstanceID=0, CurrentURI=url, CurrentURIMetaData=metadata)

        # 开始播放
        service.Play(InstanceID=0, Speed='1')

    def pause(self, device):
        service = self._find_service(device, 'AVTransport')
        if service:
            service.Pause(InstanceID=0)

    def stop(self, device):
        service = self._find_service(device, 'AVTransport')
        if service:
            service.Stop(InstanceID=0)

    def resume(self, device):
        service = self._find_service(device, 'AVTransport')
        if service:
            service.Play(InstanceID=0, Speed='1')

    def seek(self, device, target_time):
        """跳转到指定时间，target_time 格式为 HH:MM:SS"""
        service = self._find_service(device, 'AVTransport')
        if service:
            # 简单的格式修正，确保是 HH:MM:SS
            try:
                parts = target_time.strip().split(':')
                if len(parts) == 1:
                    # 假设是秒
                    seconds = int(parts[0])
                    m, s = divmod(seconds, 60)
                    h, m = divmod(m, 60)
                    target_time = f"{h:02d}:{m:02d}:{s:02d}"
                elif len(parts) == 2:
                    # MM:SS
                    target_time = f"00:{int(parts[0]):02d}:{int(parts[1]):02d}"
                elif len(parts) == 3:
                    # HH:MM:SS
                    target_time = f"{int(parts[0]):02d}:{int(parts[1]):02d}:{int(parts[2]):02d}"
            except ValueError:
                print(f"时间格式错误: {target_time}")
                return

            print(f"发送跳转指令: {target_time}")
            service.Seek(InstanceID=0, Unit='REL_TIME', Target=target_time)

            # 某些设备在 Seek 后可能会暂停或停止，尝试发送 Play 指令以确保继续播放
            try:
                service.Play(InstanceID=0, Speed='1')
            except Exception:
                pass
