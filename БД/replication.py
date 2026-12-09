"""Демонстрация логической репликации на двух временных экземплярах PostgreSQL."""
from contextlib import ExitStack
from pathlib import Path
import os
import shutil
import socket
import subprocess
import tempfile
import time

import psycopg
from psycopg import sql

HERE=Path(__file__).resolve().parent
CATALOG=("hotel_labs.hotels","hotel_labs.service_catalog")
ROLE="catalog_reader"
DB="postgres"
SLOT="hotel_catalog_sub"
PORTS=(55447,55448)

def executable(name):
    exe=name+(".exe" if os.name=="nt" else "")
    pg_bin=os.getenv("PG_BIN")
    if pg_bin:
        return str(Path(pg_bin)/exe)
    return shutil.which(exe) or str(Path("C:/Program Files/PostgreSQL/18/bin")/exe)

def postgres(name,*args,data=None):
    task=subprocess.run([executable(name),*map(str,args)],input=data,capture_output=True,timeout=60)
    if task.returncode:
        raise RuntimeError(f"{name}: {task.stderr.decode('utf-8','replace')[-2000:]}")
    return task.stdout

def port_is_free(port):
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1",port))
        except OSError:
            return False
    return True

def start(stack,path,port,logical):
    if not port_is_free(port):
        raise RuntimeError(f"Освободите учебный порт {port}.")
    postgres("initdb","-D",path,"-U","course_student","--auth=trust","--encoding=UTF8","--locale=C")
    dsn=f"host=127.0.0.1 port={port} dbname={DB} user=course_student"
    with path.with_suffix(".log").open("wb") as log:
        server=subprocess.Popen([executable("postgres"),"-D",str(path),"-h","127.0.0.1","-p",str(port),
                                 "-c","wal_level="+("logical" if logical else "replica")],
                                 stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
        stack.callback(stop,server,path)
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            if server.poll() is not None:
                raise RuntimeError(path.with_suffix(".log").read_text(errors="replace")[-1600:])
            try:
                with psycopg.connect(dsn,connect_timeout=2):
                    return dsn
            except psycopg.OperationalError:
                time.sleep(0.20)
    raise RuntimeError(f"PostgreSQL не начал принимать подключения на порту {port}.")

def stop(server,path):
    if server.poll() is None:
        try:
            postgres("pg_ctl","-D",path,"-m","fast","-w","-t","15","stop")
        finally:
            if server.poll() is None:
                server.terminate()
            server.wait(timeout=10)

def await_state(test,probe):
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        found=probe()
        if found is not None:
            print(f"{test} PASS | {found}",flush=True)
            return
        time.sleep(0.20)
    raise RuntimeError(f"{test}: состояние подписчика не достигнуто за 35 с")

def demo():
    with tempfile.TemporaryDirectory(prefix="hotel_replication_") as temp, ExitStack() as stack:
        pub_dsn=start(stack,Path(temp)/"publisher",PORTS[0],True)
        sub_dsn=start(stack,Path(temp)/"subscriber",PORTS[1],False)
        for dsn,name in ((pub_dsn,"hotel_db.sql"),(sub_dsn,"structure.sql")):
            postgres("psql","--dbname="+dsn,"-X","-v","ON_ERROR_STOP=1","-1",data=(HERE/name).read_bytes())
        pub=stack.enter_context(psycopg.connect(pub_dsn,autocommit=True))
        sub=stack.enter_context(psycopg.connect(sub_dsn,autocommit=True))
        pub.execute(f"CREATE ROLE {ROLE} LOGIN REPLICATION")
        pub.execute(f"GRANT USAGE ON SCHEMA hotel_labs TO {ROLE}")
        pub.execute(f"GRANT SELECT ON {', '.join(CATALOG)} TO {ROLE}")
        pub.execute(f"CREATE PUBLICATION hotel_catalog_pub FOR TABLE {', '.join(CATALOG)} WITH (publish='insert, update, delete')")
        replication_dsn=pub_dsn.replace("user=course_student","user="+ROLE)
        sub.execute(sql.SQL("""
            CREATE SUBSCRIPTION hotel_catalog_sub CONNECTION {} PUBLICATION hotel_catalog_pub
            WITH (copy_data=true, create_slot=true, enabled=true)
        """).format(sql.Literal(replication_dsn)))
        def initial():
            states=sub.execute("SELECT srsubstate FROM pg_subscription_rel ORDER BY 1").fetchall()
            if states!=[("r",),("r",)]:
                return None
            counts=[]
            for name in CATALOG:
                query=f"SELECT * FROM {name} ORDER BY 1"
                source=pub.execute(query).fetchall()
                target=sub.execute(query).fetchall()
                if not source or source!=target:
                    return None
                counts.append(len(target))
            return f"Обе таблицы r; {counts[0]} гостиницы, {counts[1]} услуг; строки совпадают"
        await_state("REP-01",initial)
        ident=pub.execute("""
            INSERT INTO hotel_labs.service_catalog(hotel_id,name,department,price)
            SELECT min(hotel_id),'Проверка репликации','Справочник',123.45 FROM hotel_labs.hotels
            RETURNING service_id
        """).fetchone()[0]
        def get_price():
            row=sub.execute("SELECT price FROM hotel_labs.service_catalog WHERE service_id=%s",(ident,)).fetchone()
            return None if row is None else str(row[0])
        await_state("REP-02",lambda: f"INSERT: услуга {ident}, цена 123.45" if get_price()=="123.45" else None)
        pub.execute("UPDATE hotel_labs.service_catalog SET price=190.50 WHERE service_id=%s",(ident,))
        await_state("REP-03",lambda: f"UPDATE: услуга {ident}, цена 190.50" if get_price()=="190.50" else None)
        pub.execute("DELETE FROM hotel_labs.service_catalog WHERE service_id=%s",(ident,))
        await_state("REP-04",lambda: f"DELETE: услуга {ident} отсутствует" if get_price() is None else None)
        slot=pub.execute("SELECT slot_type,plugin,active,confirmed_flush_lsn::text FROM pg_replication_slots WHERE slot_name=%s",(SLOT,)).fetchone()
        worker=sub.execute("SELECT received_lsn::text FROM pg_stat_subscription WHERE subname=%s AND worker_type='apply'",(SLOT,)).fetchone()
        if not (slot and slot[:3]==("logical","pgoutput",True) and slot[3] and worker and worker[0]):
            raise RuntimeError("Не подтверждён активный слот и прогресс применения изменений.")
        print(f"REP-05 PASS | slot logical/pgoutput active; confirmed_flush_lsn={slot[3]}; received_lsn={worker[0]}",flush=True)
        sub.execute("DROP SUBSCRIPTION hotel_catalog_sub")

if __name__=="__main__":
    demo()
