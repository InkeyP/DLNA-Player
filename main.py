import os
import sys
import questionary
from questionary import Choice
from urllib.parse import quote
from dlna import DLNAManager
from network import VideoServer, get_video_duration


def main():
    print("=== DLNA 本地视频投屏助手 ===")

    dlna_manager = DLNAManager()

    # 1. 扫描设备
    while True:
        print("\n正在扫描局域网内的 DLNA 设备 (约需 3-5 秒)...")
        devices = dlna_manager.scan(timeout=3)

        if not devices:
            action = questionary.select("未找到任何支持 DLNA 的设备。", choices=["重试", "退出"]).ask()
            if action == "退出":
                return
        else:
            break

    # 2. 选择设备
    device_choices = []
    for dev in devices:
        # 尝试获取友好的名称
        name = getattr(dev, 'friendly_name', str(dev))
        device_choices.append(Choice(title=name, value=dev))

    selected_device = questionary.select("请选择投屏设备:", choices=device_choices).ask()

    if not selected_device:
        return

    # 3. 选择文件
    video_extensions = ('.mp4', '.mkv', '.avi', '.mov', '.wmv', '.flv')

    while True:
        current_dir = questionary.path("请输入视频所在的文件夹路径:", default=r'F:\Movies').ask()
        if current_dir is None:
            return
        if os.path.isdir(current_dir):
            break
        print("路径无效，请重新输入。")

    files = [f for f in os.listdir(current_dir) if f.lower().endswith(video_extensions)]

    if not files:
        print(f"在目录 ({current_dir}) 下没有找到视频文件。")
        input("按回车键退出...")
        return

    selected_file = questionary.select("请选择要播放的视频文件:", choices=files).ask()

    if not selected_file:
        return

    # 选择字幕文件
    subtitle_file = None
    if questionary.confirm("是否加载字幕文件?", default=False).ask():
        sub_extensions = ('.srt', '.ass', '.vtt')
        sub_files = [f for f in os.listdir(current_dir) if f.lower().endswith(sub_extensions)]
        if sub_files:
            # 尝试自动匹配同名文件
            default_sub = None
            base_name = os.path.splitext(selected_file)[0]
            for sub in sub_files:
                if os.path.splitext(sub)[0] == base_name:
                    default_sub = sub
                    break

            subtitle_file = questionary.select("请选择字幕文件:", choices=sub_files, default=default_sub).ask()
        else:
            print("当前目录下未找到字幕文件。")

    # 选择字幕模式
    transcode_mode = False
    if subtitle_file:
        mode = questionary.select(
            "请选择字幕加载方式:", choices=[Choice("外挂字幕 (DLNA 协议，依赖设备支持)", "dlna"), Choice("硬字幕 (服务器端实时转码，兼容性好，支持快进)", "transcode")]
        ).ask()
        if mode == "transcode":
            transcode_mode = True

    # 4. 启动服务器
    print("\n正在启动本地 HTTP 服务器...")
    server = VideoServer(directory=current_dir, subtitle_file=os.path.join(current_dir, subtitle_file) if subtitle_file else None, transcode_mode=transcode_mode)

    # 如果是转码模式，预先获取视频时长
    if transcode_mode:
        print("正在获取视频信息...")
        duration = get_video_duration(os.path.join(current_dir, selected_file))
        if duration > 0:
            server.video_duration = duration
            print(f"视频时长: {duration} 秒")
        else:
            print("警告: 无法获取视频时长，快进功能可能不可用。请确保已安装 ffmpeg。")

    try:
        base_url = server.start()
    except Exception as e:
        print(f"服务器启动失败: {e}")
        return

    # URL 编码文件名
    video_url = f"{base_url}/{quote(selected_file)}"
    # 如果是硬字幕模式，不需要单独发送字幕 URL 给 DLNA 设备
    subtitle_url = f"{base_url}/{quote(subtitle_file)}" if subtitle_file and not transcode_mode else None

    print(f"视频地址: {video_url}")
    if subtitle_url:
        print(f"字幕地址: {subtitle_url}")

    # 5. 投屏
    device_name = getattr(selected_device, 'friendly_name', '设备')
    print(f"正在投屏到 {device_name}...")
    try:
        dlna_manager.play_url(selected_device, video_url, subtitle_url, title=selected_file)
        print("投屏指令已发送成功！")
    except Exception as e:
        print(f"投屏失败: {e}")
        print("尝试停止服务器...")
        server.stop()
        return

    # 6. 控制循环
    while True:
        action = questionary.select("播放控制:", choices=["暂停", "继续", "跳转", "停止", "退出程序 (停止播放并关闭服务器)"]).ask()

        try:
            if action == "暂停":
                dlna_manager.pause(selected_device)
                print("已暂停")
            elif action == "继续":
                dlna_manager.resume(selected_device)
                print("已继续播放")
            elif action == "跳转":
                target_time = questionary.text("请输入跳转时间 (格式 HH:MM:SS):", default="00:00:00").ask()
                if target_time:
                    dlna_manager.seek(selected_device, target_time)
                    print(f"已跳转到 {target_time}")
            elif action == "停止":
                dlna_manager.stop(selected_device)
                print("已停止播放")
            elif action == "退出程序 (停止播放并关闭服务器)":
                print("正在停止播放...")
                try:
                    dlna_manager.stop(selected_device)
                except:
                    pass
                break
        except Exception as e:
            print(f"控制指令执行失败: {e}")

    server.stop()
    print("服务器已关闭，程序退出。")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n程序被用户中断。")
        sys.exit(0)
