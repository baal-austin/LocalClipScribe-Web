def limits_for(db, owner, defaults):
    if not db.execute("SELECT to_regclass('public.local_limits')").fetchone()[0]:
        return defaults
    values = db.execute(
        "SELECT minutes,summaries,storage_mb FROM local_limits WHERE user_id=%s",
        (owner,),
    ).fetchone() or defaults
    if db.execute("SELECT to_regprocedure('public.today_bonus()')").fetchone()[0]:
        m,s = db.execute("SELECT * FROM public.today_bonus()").fetchone()
        return values[0]+m,values[1]+s,values[2]
    return values
