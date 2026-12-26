from app.release.yuanbao import profile, adapter
from start_web import connect


def main():
    email = input("请输入你自己的 LocalClipScribe 登录邮箱：").strip().lower()
    with connect("web_owner") as db:
        row = db.execute("SELECT id FROM users WHERE email=%s AND status='active'",(email,)).fetchone()
    if not row:
        raise SystemExit("未找到已启用的账户")
    directory = profile(row[0])
    if input("确认绑定到 "+email+"？输入 YES 继续：") != "YES":
        return
    if adapter().login(profile=directory):
        (directory/"enabled").touch()
        print("授权完成，可回网站提交视频号链接。")


if __name__=="__main__":
    main()
