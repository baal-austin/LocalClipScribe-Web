"""Local operator console, deliberately no HTTP administrator endpoint."""
from uuid import UUID

from start_web import connect
from app.release.config import Limits


def issue(minutes, summaries):
    import secrets, hashlib
    code = secrets.token_urlsafe(24)
    with connect("web_owner") as db:
        db.execute("INSERT INTO quota_codes(digest,minutes,summaries) VALUES (%s,%s,%s)",
                   (hashlib.sha256(code.encode()).hexdigest(), minutes, summaries))
    return code


def overview():
    defaults=Limits.load()
    with connect("web_owner") as db:
        users=db.execute("""SELECT u.id,u.email,u.status,coalesce(l.minutes,%s),
            coalesce(l.summaries,%s),coalesce(l.storage_mb,2048),
            round(coalesce(sum(a.size_bytes),0)/1048576.0,2)
            FROM users u LEFT JOIN local_limits l ON l.user_id=u.id
            LEFT JOIN assets a ON a.user_id=u.id AND a.state!='deleted'
            GROUP BY u.id,l.user_id ORDER BY u.created_at DESC""",
            (defaults.minutes,defaults.summaries)).fetchall()
        tasks=db.execute("""SELECT j.id,u.email,j.state,j.progress,j.asr_engine,j.summary_state,
            to_char(j.created_at,'YYYY-MM-DD HH24:MI'),j.title,j.deleted_at IS NOT NULL,
            EXISTS(SELECT 1 FROM documents d WHERE d.job_id=j.id AND d.user_id=j.user_id)
            FROM jobs j JOIN users u ON u.id=j.user_id ORDER BY j.created_at DESC,j.id DESC""").fetchall()
    return users,tasks


def apply(action,identifier,values=()):
    key=UUID(str(identifier))
    with connect("web_owner") as db:
        if action=="cancel":
            row=db.execute("""UPDATE jobs SET state=CASE WHEN state='queued' THEN 'cancelled' ELSE state END,
                cancel_requested_at=now(),updated_at=now() WHERE id=%s AND deleted_at IS NULL
                AND state IN ('queued','running') RETURNING id""",(key,)).fetchone()
        elif action=="limits":
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(str(key),))
            row=db.execute("""INSERT INTO local_limits VALUES(%s,%s,%s,%s)
               ON CONFLICT(user_id) DO UPDATE SET minutes=excluded.minutes,
               summaries=excluded.summaries,storage_mb=excluded.storage_mb RETURNING user_id""",
               (key,*map(int,values))).fetchone()
        elif action in ("disable","enable"):
            old,new=("active","disabled") if action=="disable" else ("disabled","active")
            row=db.execute("""UPDATE users SET status=%s,updated_at=now()
                WHERE id=%s AND status=%s AND email_verified_at IS NOT NULL RETURNING id""",
                (new,key,old)).fetchone()
            if row and action=="disable":
                db.execute("UPDATE auth_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL",(key,))
        else:
            raise ValueError
        if not row:
            raise ValueError("No eligible record")


def main():
    import tkinter as tk
    from tkinter import ttk,messagebox
    root=tk.Tk()
    root.title("LocalClipScribe · 本机管理")
    root.geometry("1120x720")
    def table(title,labels):
        ttk.Label(root,text=title,font=("Microsoft YaHei UI",12)).pack(anchor="w",padx=12,pady=8)
        frame=ttk.Frame(root)
        frame.pack(fill="both",expand=True,padx=12)
        tree=ttk.Treeview(frame,columns=labels,show="headings",selectmode="browse",height=9)
        scroll=ttk.Scrollbar(frame,command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        for i,label in enumerate(labels):
            tree.heading(label,text=label)
            tree.column(label,width=300 if i==0 else 128)
        scroll.pack(side="right",fill="y")
        tree.pack(fill="both",expand=True)
        return tree
    users=table("用户与存储",("邮箱","状态","分钟/日","摘要/日","容量 MiB","已用 MiB"))
    bar=ttk.Frame(root)
    bar.pack(fill="x",padx=12,pady=8)
    fields=[]
    for label in ("分钟","摘要","容量 MiB"):
        ttk.Label(bar,text=label).pack(side="left")
        entry=ttk.Entry(bar,width=7)
        entry.pack(side="left",padx=5)
        fields.append(entry)
    tasks=table("全部任务",("邮箱","状态","进度 %","引擎","摘要","创建时间"))
    def refresh():
        for tree,rows in zip((users,tasks),overview()):
            tree.delete(*tree.get_children())
            for key,*values in rows:
                tree.insert("","end",iid=str(key),values=values)
    def select(event):
        if users.selection():
            for box,value in zip(fields,users.item(users.selection()[0],"values")[2:5]):
                box.delete(0,"end")
                box.insert(0,value)
    users.bind("<<TreeviewSelect>>",select)
    def execute(label,action):
        tree=tasks if action=="cancel" else users
        if not tree.selection():
            return messagebox.showinfo("提示","请先选择一行")
        key=tree.selection()[0]
        if messagebox.askyesno(label,f"{label}？\n{tree.item(key,'values')[0]}\n{key}"):
            try:
                apply(action,key,[e.get() for e in fields])
                refresh()
            except Exception:
                messagebox.showerror("操作未完成","请核对状态、额度范围或数据库连接。")
    for label,action in (("保存额度","limits"),("禁用并注销","disable"),("启用","enable"),("取消转写","cancel")):
        ttk.Button(bar if action!="cancel" else root,text=label,
            command=lambda l=label,a=action:execute(l,a)).pack(side="left",padx=8,pady=6)
    def codes():
        panel=tk.Toplevel(root)
        panel.title("额度码管理 · 最多 500 条")
        grid=ttk.Treeview(panel,columns=("指纹","分钟","摘要","兑换账户","兑换日期"),show="headings")
        for col in grid["columns"]:
            grid.heading(col,text=col)
            grid.column(col,width=210 if col=="兑换账户" else 116)
        grid.pack(fill="both",expand=True)
        def reload_codes():
            with connect("web_owner") as db:
                rows=db.execute("""SELECT digest,minutes,summaries,coalesce(email,'可兑换'),redeemed_on
                    FROM quota_codes LEFT JOIN users ON users.id=redeemed_by
                    ORDER BY redeemed_on DESC,digest LIMIT 500""").fetchall()
            grid.delete(*grid.get_children())
            for key,m,n,user,date in rows:
                grid.insert("","end",iid=key,values=(key[:12],m,n,user,date or "—"))
        def revoke():
            if grid.selection() and messagebox.askyesno("作废额度码","仅作废选中的未兑换额度码？",parent=panel):
                with connect("web_owner") as db:
                    db.execute("DELETE FROM quota_codes WHERE digest=%s AND redeemed_by IS NULL",(grid.selection()[0],))
                reload_codes()
        ttk.Button(panel,text="作废选中未兑换码",command=revoke).pack()
        reload_codes()
    ttk.Button(root,text="额度码管理",command=codes).pack(side="right")
    def generate():
        from tkinter import simpledialog
        m=simpledialog.askinteger("额度码","当日增加转写分钟数",minvalue=0,maxvalue=1440)
        if m is None:return
        s=simpledialog.askinteger("额度码","当日增加摘要次数",minvalue=0,maxvalue=500)
        if s is None or not m+s:return
        code=issue(m,s)
        simpledialog.askstring("仅显示一次","复制下方额度码发给用户",initialvalue=code)
    ttk.Button(root,text="生成额度码",command=generate).pack(side="right")
    ttk.Button(root,text="刷新",command=refresh).pack(side="right",padx=12)
    refresh()
    root.mainloop()


if __name__=="__main__":
    main()
