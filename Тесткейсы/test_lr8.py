
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from secrets import token_urlsafe
import atexit
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import psycopg
from psycopg import sql as pgsql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

if __name__ != '__main__':
    raise RuntimeError('Запускайте файл как самостоятельную программу.')
if '--help' in sys.argv:
    print(__doc__)
    raise SystemExit(0)

sys.dont_write_bytecode=True
PROJECT=Path(__file__).resolve().parents[1]/'Проект'
sys.path.insert(0,str(PROJECT))
admin_dsn=os.getenv('LR8_ADMIN_DSN') or 'host=localhost dbname=postgres user=postgres'
TEST='hotel_lr8_recheck_'+uuid.uuid4().hex[:12]
ADMIN=make_conninfo(admin_dsn,dbname=TEST)
SOURCE=make_conninfo(admin_dsn,dbname=os.getenv('LR8_SOURCE_DB','hotel_db'))
bin_path=os.getenv('PG_BIN')
sql_file=os.getenv('LR8_SQL_FILE')
report=os.getenv('LR8_REPORT')

def pg_program(name):
    exe=name+('.exe' if os.name=='nt' else '')
    if bin_path:
        return str(Path(bin_path)/exe)
    return shutil.which(exe) or str(Path('C:/Program Files/PostgreSQL/18/bin')/exe)

def run_pg(name, dsn, *arguments, data=None):
    config=conninfo_to_dict(dsn)
    environment={**os.environ,'PGCLIENTENCODING':'UTF8'}
    password=config.pop('password',None)
    if password is not None:
        environment['PGPASSWORD']=password
    completed=subprocess.run([pg_program(name),'--dbname='+make_conninfo(**config),*map(str,arguments)],
                             input=data,env=environment,capture_output=True,check=False)
    if completed.returncode:
        raise RuntimeError(f'{name} завершился с кодом {completed.returncode}: '
                           +completed.stderr.decode('utf-8','replace')[:1400])
    return completed.stdout

def remove_copy():
    with psycopg.connect(admin_dsn,autocommit=True) as conn:
        conn.execute(pgsql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(pgsql.Identifier(TEST)))

with psycopg.connect(admin_dsn,autocommit=True) as conn:
    conn.execute(pgsql.SQL('CREATE DATABASE {}').format(pgsql.Identifier(TEST)))
atexit.register(remove_copy)
if sql_file:
    run_pg('psql',ADMIN,'-X','-v','ON_ERROR_STOP=1','-1',data=Path(sql_file).read_bytes())
else:
    with tempfile.TemporaryDirectory(prefix='hotel_lr8_') as directory:
        dump=Path(directory)/'copy.backup'
        run_pg('pg_dump',SOURCE,'-Fc','--no-publications','--no-subscriptions','--file',dump)
        run_pg('pg_restore',ADMIN,'--exit-on-error',dump)

# database.py opens no pool until FastAPI starts. It must see the copy on first import.
os.environ['DATABASE_URL']=ADMIN
import database
import app
from fastapi.testclient import TestClient

def check_database():
    evidence=[]
    def record(label, ok, observation):
        evidence.append((label, 'PASS' if ok else 'FAIL', observation))
        if not ok:
            raise AssertionError(f'{label}: {observation}')

    with psycopg.connect(ADMIN) as conn:
        conn.execute('SET LOCAL search_path=hotel_labs,public')
        if sql_file:
            accounts=conn.execute('SELECT count(*) FROM users WHERE password_hash IS NOT NULL').fetchone()[0]
            sessions=conn.execute('SELECT count(*) FROM app_security.sessions').fetchone()[0]
            record('DB-01',accounts==sessions==0,f'Заполненные хеши: {accounts}; сессии: {sessions}.')
        conn.execute('TRUNCATE reservations, housekeeping_tasks, maintenance_requests, purchase_requests, operational_days, stock_movements, audit_events RESTART IDENTITY CASCADE')
        current=conn.execute("SELECT (statement_timestamp() AT TIME ZONE timezone)::date FROM hotels WHERE hotel_id=1").fetchone()[0]
        a=conn.execute('CALL open_operational_day(1,%s)',(current,)).fetchone()[0]
        b=conn.execute('CALL open_operational_day(1,%s)',(current,)).fetchone()[0]
        record('DB-02',a==b and a is not None,f'Местная дата {current}: создан и возвращён один day_id={a}.')
        for label,query,args in [('DB-03','CALL open_operational_day(1,%s)',(current+timedelta(days=1),)),
                                 ('DB-04','CALL release_hotel_holds(999999)',())]:
            try:
                with conn.transaction(): conn.execute(query,args)
            except psycopg.Error as error: record(label,error.sqlstate=='22023',f'SQLSTATE {error.sqlstate}')
            else: record(label,False,'Ожидался отказ.')
        for room, tariff, duration in [(1,1,'-5 minutes'),(2,1,'5 minutes'),(7,4,'-5 minutes')]:
            booking=conn.execute("INSERT INTO reservations(guest_id,status) VALUES(1,'DRAFT') RETURNING reservation_id").fetchone()[0]
            conn.execute("""
                INSERT INTO reservation_rooms(reservation_id,room_id,tariff_id,date_from,date_to,status,hold_expires_at)
                VALUES(%s,%s,%s,%s,%s,'HELD',statement_timestamp()+%s::interval)
            """,(booking,room,tariff,current+timedelta(days=2),current+timedelta(days=3),duration))
        changed=conn.execute('CALL release_hotel_holds(1)').fetchone()[0]
        replay=conn.execute('CALL release_hotel_holds(1)').fetchone()[0]
        statuses=conn.execute("""
            SELECT b.status,rr.status FROM reservation_rooms rr JOIN reservations b USING(reservation_id)
            ORDER BY rr.room_id
        """).fetchall()
        record('DB-05',changed==1 and replay==0 and statuses==[('CANCELLED','CANCELLED'),('DRAFT','HELD'),('DRAFT','HELD')],
               f'Вызов вернул {changed}, повтор {replay}; состояния {statuses}.')
        acls=conn.execute("""
            SELECT proname FROM pg_proc p
            WHERE pronamespace='hotel_labs'::regnamespace AND prokind='p' AND NOT EXISTS (
               SELECT 1 FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
               WHERE a.grantee=0 AND privilege_type='EXECUTE')
            ORDER BY 1
        """).fetchall()
        record('DB-06',acls==[('open_operational_day',),('release_hotel_holds',)],'У PUBLIC отсутствует EXECUTE для обеих процедур.')
        rooms_q='SELECT * FROM hotel_labs.rooms WHERE category_id=1'
        conn.execute('ANALYZE rooms')
        def explain(query):
            statement='EXPLAIN (ANALYZE, BUFFERS) '+query
            return statement+';\n'+'\n'.join(r[0] for r in conn.execute(statement))
        small=explain(rooms_q)
        conn.execute("""
            INSERT INTO stock_movements(item_id,movement_kind,signed_qty,occurred_at)
            SELECT 4,'RECEIPT',1,'2024-01-01 00:00:00+03'::timestamptz+i*interval '1 minute'
            FROM generate_series(0,5999) AS g(i)
        """)
        conn.execute('ANALYZE stock_movements')
        big=explain("SELECT movement_id,signed_qty FROM hotel_labs.stock_movements "
                    "WHERE item_id=4 AND occurred_at>=timestamptz '2024-01-05 03:55:00+03' ORDER BY occurred_at")
        conn.rollback()
        return evidence,[small,big]

db_evidence,plans=([],[]) if "--targeted" in sys.argv else check_database()
def sql(q, args=(), one=True):
 with psycopg.connect(ADMIN) as conn:
  conn.execute('SET LOCAL search_path=hotel_labs,public')
  cursor=conn.execute(q,args)
  if cursor.description:
   return cursor.fetchone() if one else cursor.fetchall()

def scalar(q,args=()):return sql(q,args)[0]
assert scalar('select current_database()')==TEST
PASSWORD=token_urlsafe(24)
# Deterministic fixtures only in the disposable database.
sql('TRUNCATE reservations,housekeeping_tasks,maintenance_requests,purchase_requests,operational_days,integration_messages,loyalty_ledger,stock_movements,audit_events RESTART IDENTITY CASCADE')
sql('TRUNCATE app_security.sessions')
sql("UPDATE rooms SET operational_status='READY'")
sql('UPDATE users SET password_hash=%s,active=true',(database.passwords.hash(PASSWORD),))
TODAY=scalar("select (statement_timestamp() AT TIME ZONE timezone)::date from hotels where hotel_id=1")
for h in [1,2,3]:sql('insert into operational_days(hotel_id,business_date) values(%s,%s)',(h,TODAY))
ROLES={'guest':1,'reception':2,'manager':3,'housekeeping':4,'engineer':5,'procurement':6,'accountant':7,'network':8,'admin':9}
EMAILS={k:scalar('select email from users where user_id=%s',(v,)) for k,v in ROLES.items()}
NAMES={k:scalar('select full_name from users where user_id=%s',(v,)) for k,v in ROLES.items()}
results=[]; ctx={}; clients={}; csrf={}; checks=[]
def req(role, method, path, payload=None, expected=None, headers=None):
 client=clients[role] if role else anon
 request_headers={'X-CSRF-Token':csrf.get(role,'')} if role else {}
 response=client.request(method,path,json=payload,headers=request_headers if headers is None else headers)
 if expected is not None:
  check(response.status_code in ([expected] if isinstance(expected,int) else expected),
        f'HTTP {response.status_code}; ожидается {expected}')
 return response

def cmd(role,action,id='',data=None,expected=200,rid=None):
 return req(role,'POST','/api/commands/'+action,{'id':str(id),'data':data or {},'request_id':str(rid or uuid.uuid4())},expected)
def check(ok,message):
 checks.append({'ok':bool(ok),'criterion':message})
 assert ok,message
def case(id,title,links,scenario,pre,data,steps,expected):
 def decorate(fn):
  def run():
   global checks
   checks=[]; status='PASS'; actual=''
   t=time.perf_counter()
   try:
    value=fn(); actual=str(value or 'Все указанные утверждения подтверждены.')
   except KeyError as e:status='Не проверено';actual='Нет результата зависимого шага: '+str(e)
   except AssertionError as e:status='FAIL';actual=str(e)
   except Exception as e:status='Не проверено';actual=type(e).__name__+': '+str(e)
   row={'id':id,'title':title,'status':status,'actual':actual,
        'elapsed_ms':round((time.perf_counter()-t)*1000,2),'executed_at':datetime.now(timezone.utc).isoformat()}
   results.append(row)
   print(id,status,title,actual[:150],flush=True)
  run.case_id=id
  tasks.append(run);return run
 return decorate
tasks=[]
def booking_data(start=TODAY,end=None,people=1,room=None):
 d={'guest':'Тестовый гость ЛР8','email':EMAILS['guest'],'checkin':str(start),'checkout':str(end or start+timedelta(days=2)),'people':people}
 if room:d['room']=str(room)
 return d
def new_booking(room=1,start=TODAY,end=None):
 r=cmd('guest','new-booking',room,booking_data(start,end));return r.json()['target'].split('/')[-1]
def rid(br):return int(br.split('-')[-1])
def folio(br):return scalar('select folio_id from folios where reservation_room_id=%s',(rid(br),))
@case('TC-001','Доступность приложения и реальной тестовой БД','NFR-4.10.1','Инфраструктура','Восстановлена отдельная БД',TEST,'1. GET /api/health. 2. Сверить имя БД, таблицы и представления.','HTTP 200; используется тестовая БД, 31 предметная таблица, 7 представлений.')
def _():
 r=req(None,'GET','/api/health',expected=200).json();check(r['database']==TEST,'Подключена отдельная БД');check(r['tables']==31 and r['views']==7,'31 таблица и 7 представлений');return r
@case('TC-002','Защищённый API без входа','FR-2.1.2 NFR-4.4.1 UC-03','UC-03: B→A1','Нет cookie','GET /api/state','1. Запросить состояние без входа.','HTTP 401; предметные данные отсутствуют.')
def _():req(None,'GET','/api/state',expected=401)
@case('TC-003','Вход и данные девяти ролей','FE-1 FR-2.1.1 FR-2.1.2 NFR-4.4.2 UC-26','UC-26: B','Девять активных тестовых учётных записей','9 ролей; пароль тестового стенда','1. Войти каждой ролью. 2. GET /api/state. 3. Сверить роль и область данных.','Вход успешен; гость не получает внутренние финансовые и административные коллекции.')
def _():
 for role in ROLES:
  r=req(role,'POST','/api/auth/login',{'email':EMAILS[role],'password':PASSWORD},200).json();csrf[role]=r['csrf'];check(r['account']['role']==role,'Роль '+role)
  s=req(role,'GET','/api/state',expected=200).json()['state'];ctx['state_'+role]=s
  if role=='guest':check(not s['payments'] and not s['users'][1:] and not s['events'],'Гость не видит служебные данные')
 return '9 успешных входов и 9 чтений состояния; роль проверена для каждой учётной записи.'
@case('TC-004','Неверный пароль','NFR-4.4.1','UC-03: B→A1','Активный гость','guest@example.test; пароль Wrong-2026!','1. Войти с неправильным паролем.','HTTP 401.')
def _():req(None,'POST','/api/auth/login',{'email':EMAILS['guest'],'password':'Wrong-2026!'},401)
@case('TC-005','Ограничение после пяти ошибок входа','NFR-4.4.8','Безопасность: отрицательный','Несуществующая учётная запись; чистый счётчик','bruteforce@lr8.test; 6 неверных входов','1. Выполнить пять неверных входов. 2. Повторить шестой раз.','После пяти ошибок шестая попытка ограничена (429), событие безопасности записано.')
def _():
 for i in range(5):req(None,'POST','/api/auth/login',{'email':'bruteforce@lr8.test','password':'Wrong-2026!'},401)
 r=req(None,'POST','/api/auth/login',{'email':'bruteforce@lr8.test','password':'Wrong-2026!'});check(r.status_code==429,'Шестая попытка должна быть ограничена, получено '+str(r.status_code))
 key=hashlib.sha256(b'testclient\0bruteforce@lr8.test').hexdigest()
 counts=sql("select count(*) filter(where action='LOGIN_FAILURE'),count(*) filter(where action='LOGIN_BLOCKED') from audit_events where entity_type='authentication' and details->>'key'=%s",(key,))
 check(counts==(5,1) and r.headers.get('retry-after')=='60','Пять отказов, одно событие блокировки, Retry-After 60')
 return 'Пять HTTP 401, затем HTTP 429; зарегистрировано LOGIN_BLOCKED.'
@case('TC-006','Регистрация гостя и уникальность почты','FR-2.1.1 UC-01 FE-1','UC-01: B; A-дубликат','Почта отсутствует','lr8.register@example.test; имя Тест ЛР8; телефон +79990000000','1. Зарегистрировать гостя. 2. Повторить запрос. 3. Сверить единственность записи.','201 и роль guest; повтор 409; одна запись.')
def _():
 data={'email':'lr8.register@example.test','password':PASSWORD,'repeat':PASSWORD,'name':'Тест ЛР8','phone':'+79990000000','consent':True}
 r=req(None,'POST','/api/auth/register',data,201);check(r.json()['account']['role']=='guest','Саморегистрация только гостя');req(None,'POST','/api/auth/register',data,409);check(scalar('select count(*) from users where email=%s',(data['email'],))==1,'Нет дубликата пользователя')
@case('TC-007','Отказ регистрации без согласия','UC-01 FR-2.1.1','UC-01: A-нет согласия','Почта отсутствует','lr8.noconsent@example.test; consent=false','1. Передать корректные данные без согласия. 2. Проверить отсутствие записи.','HTTP 400; пользователь не создан.')
def _():
 req(None,'POST','/api/auth/register',{'email':'lr8.noconsent@example.test','password':PASSWORD,'repeat':PASSWORD,'name':'Тест ЛР8','phone':'+79990000000','consent':False},400);check(scalar("select count(*) from users where email='lr8.noconsent@example.test'")==0,'Пользователь не создан')
@case('TC-008','CSRF и чужой Origin','','Безопасность: отрицательный','Гость авторизован','profile; отсутствует CSRF; Origin=https://other.example','1. Выполнить команду без CSRF. 2. Повторить с чужим Origin.','Оба запроса отклонены 403.')
def _():
 p={'id':'','data':{'name':'Тест','email':EMAILS['guest'],'phone':'+79990000000'}}
 req('guest','POST','/api/commands/profile',p,403,headers={});req('guest','POST','/api/commands/profile',p,403,headers={'Origin':'https://other.example','X-CSRF-Token':csrf['guest']})
@case('TC-009','Гость не меняет тарифы','BR-3.2.6 NFR-4.4.2 FR-2.1.2','UC-18: A-права','Вход гостем','tariff TR-1; пустые данные','1. Отправить команду изменения тарифа от гостя.','HTTP 403 до изменения данных.')
def _():cmd('guest','tariff','TR-1',{},403)
@case('TC-010','Область доступа сотрудника','BR-3.2.17 FR-2.1.2 NFR-4.4.10','UC-12: A-чужая гостиница','Менеджер имеет доступ только к гостинице 1','Номер 7 гостиницы 2; статус CLEANING','1. Изменить статус чужого номера. 2. Проверить исходный статус.','HTTP 403; статус не изменён.')
def _():
 before=scalar('select operational_status from rooms where room_id=7');cmd('manager','room-status','7',{'status':'CLEANING'},403);check(scalar('select operational_status from rooms where room_id=7')==before,'Чужой номер не изменён')
@case('TC-011','Создание брони и связанных сущностей','FE-4 UC-03 FR-2.2.6 BR-3.1.3 BR-3.5.1','UC-03: B (локальная часть)','Номер 1 READY; тариф 4800 RUB; вход гостем','18–20.11.2026; room=1; people=1','1. Создать бронь. 2. Прочитать reservation_rooms, folios и reservation_guests.','Подтверждённая бронь, 2 ночи, сумма 9600; один folio; участник.')
def _():
 ctx['br']=new_booking();r=sql('select status,price_total from reservation_rooms where reservation_room_id=%s',(rid(ctx['br']),));check(r[0]=='CONFIRMED' and float(r[1])==9600,'CONFIRMED и 9600 RUB');check(scalar('select count(*) from folios where reservation_room_id=%s',(rid(ctx['br']),))==1,'Один folio');check(scalar('select count(*) from reservation_guests where reservation_room_id=%s',(rid(ctx['br']),))==1,'Участник создан');return ctx['br']+'; 9600 RUB'
@case('TC-012','Повтор UUID и изменение данных того же UUID','NFR-4.3.2 NFR-4.10.2','UC-03: A-повтор запроса','Свободен номер 2','room=2; 23–25.11.2026; фиксированный UUID на две одинаковые команды','1. Создать бронь. 2. Повторить UUID с тем же телом. 3. Изменить people с тем же UUID.','Одна бронь; повтор возвращает тот же target; изменённое тело отклонено 409.')
def _():
 u=uuid.uuid4();d=booking_data(TODAY+timedelta(days=40));a=cmd('guest','new-booking','2',d,rid=u).json();b=cmd('guest','new-booking','2',d,rid=u).json();check(a['target']==b['target'],'Возвращена исходная бронь');d['people']=2;cmd('guest','new-booking','2',d,409,rid=u);check(scalar('select count(*) from reservations where external_reference=%s',(f'LR7:1:{u}',))==1,'Одна запись после повторов')
@case('TC-013','Конфликт пересекающихся броней','BR-3.2.1 FR-2.2.6 FE-4','UC-03: B→A3','Существует бронь номера 1 на 18–20.11','room=1; 19–21.11.2026','1. Создать пересекающуюся бронь. 2. Сверить число броней.','HTTP 409; новых записей нет.')
def _():
 n=scalar('select count(*) from reservations');cmd('guest','new-booking','1',booking_data(TODAY+timedelta(days=1)),409);check(scalar('select count(*) from reservations')==n,'При конфликте новых броней нет')
@case('TC-014','Смежные даты без пересечения','BR-3.2.1 BR-3.4.1','UC-03: граница интервала','Первая бронь номера 1 заканчивается 20.11','room=1; 20–22.11.2026','1. Создать бронь с заездом в дату выезда первой.','HTTP 200; смежные интервалы разрешены.')
def _():ctx['adjacent']=new_booking(1,TODAY+timedelta(days=2))
@case('TC-015','Нулевая длительность и превышение вместимости','BR-3.2.3 UC-03','UC-03: A-неверные данные','Номер 3 вместимостью 2','checkin=checkout=18.11; people=3 для двухместного номера','1. Передать равные даты. 2. Передать три гостя. 3. Сверить отсутствие записей.','Оба запроса отклонены 400; частичных броней нет.')
def _():
 n=scalar('select count(*) from reservations');cmd('guest','new-booking','3',booking_data(TODAY,TODAY),400);cmd('guest','new-booking','3',booking_data(people=3),400);check(scalar('select count(*) from reservations')==n,'Брони не созданы')
@case('TC-016','Одновременные продажи одного номера','QR-3 BR-3.2.1 NFR-4.10.3','UC-03: B∥B','Номер 3 свободен на 28–30.11','Два параллельных POST; разные UUID; room=3','1. Одновременно отправить две команды. 2. Сверить статусы и БД.','Одна команда 200, другая 409; ровно одна бронь.')
def _():
 from concurrent.futures import ThreadPoolExecutor
 before=scalar('select count(*) from reservations');d=booking_data(TODAY+timedelta(days=10))
 def send(i):return cmd('guest','new-booking','3',d,expected=None).status_code
 with ThreadPoolExecutor(max_workers=2) as e:statuses=list(e.map(send,range(2)))
 check(sorted(statuses)==[200,409],'Статусы '+str(statuses));check(scalar('select count(*) from reservations')==before+1,'Создана ровно одна бронь');return statuses
@case('TC-017','Изменение бронирования до заезда','FE-5 UC-04 BR-3.5.1','UC-04: B-изменение','Бронь смежного периода','room=1; 20–23.11.2026; people=1','1. Изменить дату выезда. 2. Сверить новую сумму.','Три ночи; стоимость 14400.')
def _():
 cmd('guest','edit-booking',ctx['adjacent'],booking_data(TODAY+timedelta(days=2),TODAY+timedelta(days=5),room=1));check(float(scalar('select price_total from reservation_rooms where reservation_room_id=%s',(rid(ctx['adjacent']),)))==14400,'Пересчитано 14400 RUB')
@case('TC-018','Отмена неоплаченной брони','FE-5 UC-04','UC-04: B-отмена','Неоплаченная смежная бронь','BR из TC-014','1. Отменить бронь. 2. Проверить статус и историю.','CANCELLED; история сохранена.')
def _():
 cmd('guest','cancel-booking',ctx['adjacent']);check(scalar('select status from reservation_rooms where reservation_room_id=%s',(rid(ctx['adjacent']),))=='CANCELLED','CANCELLED')
@case('TC-019','Чужое бронирование скрыто от гостя','FR-2.1.2 NFR-4.4.10','UC-04: A-чужая бронь','Создана бронь другого гостя в тестовой копии','Новый владелец lr8.other@example.test','1. Создать чужую бронь через стойку. 2. Попытаться отменить от первого гостя.','HTTP 404; бронь не отменена.')
def _():
 d=booking_data(TODAY+timedelta(days=15));d['email']='lr8.other@example.test';r=cmd('reception','new-booking','2',d);br=r.json()['target'].split('/')[-1];cmd('guest','cancel-booking',br,{},404)
@case('TC-020','Группа из двух номеров','FE-16 UC-05 NFR-4.3.2','UC-05: B','Номера 1,2 свободны на 08–10.12','Группа ЛР8; 2 участника; rooms=[1,2]; без договора','1. Создать группу. 2. Сверить два размещения и участников.','Два связанных размещения в одной группе; два участника.')
def _():
 d={'name':'Группа ЛР8','contact':'Тестовый гость','email':EMAILS['guest'],'contract':'Без договора','hotel':1,'from':str(TODAY+timedelta(days=20)),'to':str(TODAY+timedelta(days=22)),'guests':'Иван Тестов\nПётр Тестов','rooms':['1','2']};ctx['groupdata']=d
 r=cmd('reception','new-group','',d);ctx['group']=r.json()['target'];g=int(ctx['group'].split('-')[-1]);check(scalar('select count(*) from reservation_rooms where reservation_id=%s',(g,))==2,'Два размещения');check(scalar('select count(*) from reservation_guests g join reservation_rooms rr using(reservation_room_id) where rr.reservation_id=%s',(g,))==2,'Два участника')
@case('TC-021','Группа с конфликтом: откат целиком','FE-16 UC-05 NFR-4.3.2','UC-05: A-конфликт одного номера','Номер 1 уже занят группой на 08–10.12','rooms=[1,3] на тот же период','1. Отправить группу с одним конфликтующим номером. 2. Сверить число групп, folio и участников.','HTTP 409; ни одна часть новой группы не сохранена.')
def _():
 tables=['reservations','reservation_rooms','reservation_guests','folios'];before=[scalar('select count(*) from '+t) for t in tables];d={**ctx['groupdata'],'rooms':['1','3']};cmd('reception','new-group','',d,409);check([scalar('select count(*) from '+t) for t in tables]==before,'Полный откат четырёх таблиц')
@case('TC-022','Оплата, проводка и фискальная запись','FR-2.3.5 FR-2.3.6 UC-19 BR-3.1.8 FE-12','UC-19: B (локальный учёт)','Бронь TC-011; задолженность 9600','amount=1000; method=Наличные','1. Оплатить 1000. 2. Проверить связанные записи.','Один платёж, одна проводка PAYMENT, одна запись чека; внешний чек не подтверждается.')
def _():
 u=uuid.uuid4();ctx['payuuid']=u;cmd('accountant','payment',ctx['br'],{'amount':'1000','method':'Наличные'},rid=u);r=sql('select p.amount,e.signed_amount,(select count(*) from fiscal_receipts f where f.payment_id=p.payment_id) from payment_transactions p join folio_entries e on e.entry_id=p.folio_entry_id where p.provider_transaction_id=%s',(str(u),));check(float(r[0])==1000 and float(r[1])==-1000 and r[2]==1,'1000 / -1000 / 1 чек');return 'Локальные записи созданы; эквайринг и ОФД не вызывались.'
@case('TC-023','Повтор оплаты не дублирует списание','NFR-4.3.2 NFR-4.10.2','UC-19: A-повтор','Успешна TC-022','Тот же UUID и amount=1000','1. Повторить оплату. 2. Проверить число платежей.','Остаётся один платёж.')
def _():
 cmd('accountant','payment',ctx['br'],{'amount':'1000','method':'Наличные'},rid=ctx['payuuid']);check(scalar('select count(*) from payment_transactions where provider_transaction_id=%s',(str(ctx['payuuid']),))==1,'Повтор не создал платёж')
@case('TC-024','Недопустимые суммы оплаты','UC-19 NFR-4.3.2','UC-19: A-сумма','Бронь TC-011; остаток 8600','amount=0; -1; 99999; null; method=Наличные','1. Передать каждое неверное значение. 2. Сверить число платежей.','Все операции отклонены 400; финансовых записей не добавилось.')
def _():
 n=scalar('select count(*) from payment_transactions')
 for amount in [0,-1,99999,None]:cmd('accountant','payment',ctx['br'],{'amount':amount,'method':'Наличные'},400)
 check(scalar('select count(*) from payment_transactions')==n,'Нет платежей после отказов')
@case('TC-025','Возврат с основанием','FR-2.3.6 BR-3.2.15 UC-19 FE-12 FE-22','UC-19: B-возврат','Оплачено 1000; возвратный тариф','amount=200; reason=Корректировка теста; method=Наличные','1. Вернуть 200. 2. Проверить вид, знак, автора и основание проводки.','REFUND 200, положительная проводка, непустое основание и автор.')
def _():
 u=uuid.uuid4();cmd('accountant','refund',ctx['br'],{'amount':200,'method':'Наличные','reason':'Корректировка теста'},rid=u);r=sql('select p.payment_kind,e.signed_amount,e.reason,e.posted_by from payment_transactions p join folio_entries e on e.entry_id=p.folio_entry_id where p.provider_transaction_id=%s',(str(u),));check(r[0]=='REFUND' and float(r[1])==200 and r[2] and r[3]==7,'Возврат и основание сохранены')
@case('TC-026','Возврат сверх оплаты и без основания','BR-3.2.4 BR-3.2.15 FE-22','UC-19: A-возврат','Чистая оплата 800','amount=801; затем reason пустая','1. Превысить доступный возврат. 2. Удалить основание.','Обе операции отклонены 400.')
def _():
 cmd('accountant','refund',ctx['br'],{'amount':801,'method':'Наличные','reason':'Тест'},[400,409]);cmd('accountant','refund',ctx['br'],{'amount':1,'method':'Наличные','reason':''},400)
@case('TC-027','Заезд и проверка документа','UC-09 BR-3.2.2 BR-3.4.2 FE-6 BR-3.1.2','UC-09: B; A-нет проверки','Бронь TC-011; дата 18.11; номер READY','Паспорт РФ; тестовый номер документа; verified=false/true','1. Попытаться без подтверждения. 2. Подтвердить документ. 3. Проверить проживание.','Отказ 400 без подтверждения; затем ACTIVE и OCCUPIED.')
def _():
 d={'documentType':'Паспорт РФ','documentNumber':'TEST-LR8-0001','verified':False};cmd('reception','check-in',ctx['br'],d,400);d['verified']=True;cmd('reception','check-in',ctx['br'],d);check(scalar('select status from stays where reservation_room_id=%s',(rid(ctx['br']),))=='ACTIVE','Проживание ACTIVE');check(scalar('select status from reservation_rooms where reservation_room_id=%s',(rid(ctx['br']),))=='OCCUPIED','Размещение OCCUPIED')
@case('TC-028','Выезд при задолженности','UC-10 BR-3.5.2','UC-10: A-долг','Гость проживает; не полностью оплачен счёт','verified=true; долг 8800','1. Оформить выезд без погашения. 2. Проверить активность проживания.','HTTP 409; проживание остаётся ACTIVE.')
def _():
 cmd('reception','check-out',ctx['br'],{'verified':True},409);check(scalar('select status from stays where reservation_room_id=%s',(rid(ctx['br']),))=='ACTIVE','При долге проживание сохранено')
@case('TC-029','Нельзя освободить занятый номер','UC-12 BR-3.4.2 FE-7','UC-12: A-проживает гость','В номере 1 ACTIVE','room=1; status=READY','1. Менеджер меняет статус на READY.','HTTP 409; проживание сохраняется.')
def _():cmd('manager','room-status','1',{'status':'READY'},409)
@case('TC-030','Заказ дополнительной услуги','UC-06 FR-2.4.3 BR-3.1.4','UC-06: B-заказ','Бронь активна; услуга 1 по 950','booking=TC-011; quantity=2; service=1','1. Заказать два завтрака. 2. Сверить количество и цену заказа.','В service_orders сохранено количество 2, цена 950.')
def _():
 cmd('guest','service','1',{'booking':ctx['br'],'quantity':2});r=sql('select quantity,unit_price from service_orders where reservation_room_id=%s order by service_order_id desc limit 1',(rid(ctx['br']),));check(float(r[0])==2 and float(r[1])==950,'Заказ 2 × 950')
@case('TC-031','Начисление услуги после оказания','UC-16 BR-3.2.11 BR-3.3.6','UC-16: B','Заказ TC-030 ещё не оказан','service_orders.status=ORDERED; начисление 1900','1. Сверить отсутствие преждевременного начисления. 2. Подтвердить оказание в БД. 3. Сверить начисление.','До оказания начисления нет; после оказания одна проводка 1900.')
def _():
 so=scalar('select service_order_id from service_orders where reservation_room_id=%s order by service_order_id desc limit 1',(rid(ctx['br']),));check(scalar("select count(*) from folio_entries where service_order_id=%s",(so,))==0,'До оказания начисления нет');sql("update service_orders set status='COMPLETED' where service_order_id=%s",(so,))
 check(float(scalar('select coalesce(sum(signed_amount),0) from folio_entries where service_order_id=%s',(so,)))==1900,'После оказания должна автоматически появиться проводка 1900')
 sql("update service_orders set status='COMPLETED' where service_order_id=%s",(so,))
 count,amount=sql("select count(*),sum(signed_amount) from folio_entries where service_order_id=%s and operation_kind='SERVICE'",(so,))
 check(count==1 and amount==1900,'Повторный UPDATE оставил одну проводку 1900')
 check(scalar("select completed_at is not null from service_orders where service_order_id=%s",(so,)),'Проставлена отметка оказания')
 return 'Прямой UPDATE начислил 1900 RUB; повтор сохранил ровно одну проводку SERVICE.'
@case('TC-032','Ущерб гостя и начисление на счёт','UC-15 FE-25 BR-3.2.10','UC-15: B','Открытый folio','description=Повреждение стула ЛР8; amount=500; payer=Гость','1. Зарегистрировать ущерб. 2. Проверить ремонтное основание и проводку.','DAMAGE 500 со ссылкой на maintenance_requests.')
def _():
 cmd('reception','damage',ctx['br'],{'description':'Повреждение стула ЛР8','amount':500,'payer':'Гость'});r=sql("select e.signed_amount,m.damage_assessment from folio_entries e join maintenance_requests m using(maintenance_id) where e.folio_id=%s and operation_kind='DAMAGE'",(folio(ctx['br']),));check(float(r[0])==500 and r[1]['confirmed'],'Ущерб подтверждён и начислен')
@case('TC-033','Выезд, закрытый folio и задание уборки','UC-10 FE-6 BR-3.3.2 FE-7 FE-12 FE-17','UC-10: B','Гость проживает; услуги и ущерб учтены','Погасить остаток по price_total + проводки; verified=true','1. Оплатить остаток. 2. Оформить выезд. 3. Сверить folio, проживание, номер и уборку.','Folio CLOSED; stays CLOSED; номер CLEANING; создано задание.')
def _():
 due=scalar('select price_total from reservation_rooms where reservation_room_id=%s',(rid(ctx['br']),))+scalar("select coalesce(sum(signed_amount),0) from folio_entries where folio_id=%s and operation_kind<>'LODGING'",(folio(ctx['br']),));cmd('accountant','payment',ctx['br'],{'amount':str(due),'method':'Наличные'});cmd('reception','check-out',ctx['br'],{'verified':True});check(scalar('select status from folios where folio_id=%s',(folio(ctx['br']),))=='CLOSED','Счёт CLOSED');check(scalar('select status from stays where reservation_room_id=%s',(rid(ctx['br']),))=='CLOSED','Проживание CLOSED');check(scalar('select operational_status from rooms where room_id=1')=='CLEANING','Номер CLEANING');check(scalar("select count(*) from housekeeping_tasks where room_id=1 and task_type='CHECKOUT'")>=1,'Создана уборка после выезда')
@case('TC-034','Создание и завершение уборки','UC-13 FR-2.4.1 BR-3.2.7 BR-3.3.3 FE-17','UC-13: B','Номер 2 свободен; уборщик активен','room=2; assignee=Ольга Климова; type=Плановая; priority=Высокий','1. Создать задание. 2. IN_PROGRESS. 3. DONE. 4. Сверить результат, исполнителя, статус номера.','Задание DONE с результатом и исполнителем; номер READY.')
def _():
 cmd('housekeeping','new-cleaning','',{'room':'2','assignee':NAMES['housekeeping'],'type':'Плановая','priority':'Высокий'});hk=scalar('select max(housekeeping_id) from housekeeping_tasks');ctx['hk']=hk;cmd('housekeeping','cleaning-status',f'HK-{hk}',{'status':'IN_PROGRESS'});cmd('housekeeping','cleaning-status',f'HK-{hk}',{'status':'DONE'});r=sql('select status,result,assigned_to from housekeeping_tasks where housekeeping_id=%s',(hk,));check(r[0]=='DONE' and r[1] and r[2]==4,'DONE, результат и исполнитель');check(scalar('select operational_status from rooms where room_id=2')=='READY','Номер READY')
@case('TC-035','Завершённая уборка защищена от перезаписи','UC-13','UC-13: A-повтор завершения','Завершена TC-034','HK из TC-034; status=IN_PROGRESS','1. Вернуть завершённое задание в работу.','HTTP 409; DONE сохранён.')
def _():cmd('housekeeping','cleaning-status',f"HK-{ctx['hk']}",{'status':'IN_PROGRESS'},409)
@case('TC-036','Блокирующий ремонт исключает номер из продажи','UC-14 FR-2.4.2 BR-3.2.8 BR-3.3.4 FE-24','UC-14: B→A-блокировка','Номер 3 без проживания','room=3; asset=Кондиционер; priority=Высокий','1. Создать ремонт. 2. Попытаться забронировать.','Заявка blocking=true; бронь отклонена 409.')
def _():
 cmd('engineer','new-repair','',{'room':'3','asset':'Кондиционер','description':'Не работает охлаждение ЛР8','priority':'Высокий'});ctx['repair']=scalar('select max(maintenance_id) from maintenance_requests');check(scalar('select blocking from maintenance_requests where maintenance_id=%s',(ctx['repair'],)),'Блокирующий ремонт');cmd('guest','new-booking','3',booking_data(TODAY+timedelta(days=30)),409)
@case('TC-037','Возврат после ремонта через уборку','UC-14 BR-3.2.9 BR-3.3.3 FE-24','UC-14: B-завершение','Блокирующий ремонт TC-036','work=Заменён модуль ЛР8','1. Завершить ремонт. 2. Проверить CLEANING. 3. Завершить созданную уборку. 4. Проверить READY.','После ремонта CLEANING; после уборки READY.')
def _():
 cmd('engineer','finish-repair',f"MR-{ctx['repair']}",{'work':'Заменён модуль ЛР8'});check(scalar('select operational_status from rooms where room_id=3')=='CLEANING','После ремонта CLEANING');hk=scalar("select max(housekeeping_id) from housekeeping_tasks where room_id=3 and status<>'DONE'");cmd('housekeeping','cleaning-status',f'HK-{hk}',{'status':'DONE'});check(scalar('select operational_status from rooms where room_id=3')=='READY','После уборки READY')
@case('TC-038','Повторное завершение ремонта отклонено','UC-14 FR-2.4.2 FE-24','UC-14: A-повтор','TC-037 выполнен','MR из TC-036; work=Повтор','1. Завершить ремонт повторно.','HTTP 409.')
def _():cmd('engineer','finish-repair',f"MR-{ctx['repair']}",{'work':'Повтор'},409)
@case('TC-039','Заявка на закупку и запрет заказа до согласования','UC-22 UC-23 BR-3.2.12','UC-23: B→A1','Снабженец гостиницы 1','item=ST-4; quantity=2; amount=320','1. Создать заявку. 2. Попытаться оформить заказ без согласования.','Заявка создана; заказ отклонён 409.')
def _():
 cmd('procurement','new-request','',{'item':'ST-4','quantity':2,'amount':320,'title':'Лампочки ЛР8','lines':'Две LED-лампы'});ctx['pr']=scalar('select max(request_id) from purchase_requests');ctx['orderdata']={'supplier':'Демо-поставщик «Чистый дом»','delivery':str(TODAY+timedelta(days=1)),'item':'ST-4','quantity':2,'price':160};cmd('procurement','new-order',f"PR-{ctx['pr']}",ctx['orderdata'],409)
@case('TC-040','Согласование и заказ поставщику','UC-22 UC-23 BR-3.1.7 BR-3.3.8 FR-2.4.6 BR-3.5.5','UC-23: B (локальная часть)','Заявка TC-039','status=APPROVED; comment=Лимит подтверждён','1. Согласовать заявку. 2. Создать заказ. 3. Проверить связь и сумму.','Заказ ORDERED на 320; связь с согласованной заявкой и поставщиком.')
def _():
 cmd('procurement','request-decision',f"PR-{ctx['pr']}",{'status':'APPROVED','comment':'Лимит подтверждён'});cmd('procurement','new-order',f"PR-{ctx['pr']}",ctx['orderdata']);ctx['po']=scalar('select max(order_id) from purchase_orders');r=sql('select request_id,supplier_id,total_amount,status from purchase_orders where order_id=%s',(ctx['po'],));check(r[0]==ctx['pr'] and r[1] and float(r[2])==320 and r[3]=='ORDERED','Согласованная заявка, поставщик, сумма 320')
@case('TC-041','Повторный заказ по заявке отклонён','UC-23','UC-23: A-дубликат','Существует заказ TC-040','Те же PR и данные заказа','1. Создать второй действующий заказ.','HTTP 409; один заказ по заявке.')
def _():
 cmd('procurement','new-order',f"PR-{ctx['pr']}",ctx['orderdata'],409);check(scalar('select count(*) from purchase_orders where request_id=%s',(ctx['pr'],))==1,'Один заказ')
@case('TC-042','Частичная поставка и остаток','UC-24 UC-23 BR-3.4.7','UC-23: B→A4','Заказ на 2 штуки','received_0=1; comment=Первая часть','1. Запомнить складской остаток. 2. Принять одну штуку. 3. Сверить движение и PARTIAL.','Остаток увеличен на 1; заказ PARTIAL.')
def _():
 ctx['stockbefore']=scalar('select coalesce(sum(signed_qty),0) from stock_movements where item_id=4');u=uuid.uuid4();ctx['receiveuuid']=u;cmd('procurement','receive-order',f"PO-{ctx['po']}",{'received_0':1,'comment':'Первая часть'},rid=u);check(scalar('select status from purchase_orders where order_id=%s',(ctx['po'],))=='PARTIAL','Заказ PARTIAL');check(scalar('select coalesce(sum(signed_qty),0) from stock_movements where item_id=4')==ctx['stockbefore']+1,'Остаток +1')
@case('TC-043','Сверхприёмка и дробное штучное количество','UC-24 BR-3.2.13 NFR-4.3.2','UC-24: A-количество','Осталась 1 лампа','received_0=2; затем 0.5','1. Превысить остаток. 2. Принять половину штучного товара. 3. Проверить движения.','Оба отказа 400; остаток неизменен.')
def _():
 n=scalar('select count(*) from stock_movements');cmd('procurement','receive-order',f"PO-{ctx['po']}",{'received_0':2},400);cmd('procurement','receive-order',f"PO-{ctx['po']}",{'received_0':0.5},400);check(scalar('select count(*) from stock_movements')==n,'Движений после отказов нет')
@case('TC-044','Идемпотентность и полная поставка','UC-24 BR-3.4.7 NFR-4.10.2','UC-24: A-повтор→B','Осталась 1 штука; выполнена частичная приёмка','Повтор UUID TC-042; затем новый UUID, received_0=1','1. Повторить частичную приёмку. 2. Принять остаток. 3. Сверить сумму и статус.','Итого +2; заказ RECEIVED; повтор UUID не увеличил остаток.')
def _():
 cmd('procurement','receive-order',f"PO-{ctx['po']}",{'received_0':1,'comment':'Первая часть'},rid=ctx['receiveuuid']);check(scalar('select coalesce(sum(signed_qty),0) from stock_movements where item_id=4')==ctx['stockbefore']+1,'Повтор не удвоил приход');cmd('procurement','receive-order',f"PO-{ctx['po']}",{'received_0':1});check(scalar('select status from purchase_orders where order_id=%s',(ctx['po'],))=='RECEIVED','Заказ RECEIVED');check(scalar('select coalesce(sum(signed_qty),0) from stock_movements where item_id=4')==ctx['stockbefore']+2,'Итого +2')
@case('TC-045','Запрет отрицательного складского остатка','BR-3.2.14','Склад: отрицательный','Товар ST-4; исходный остаток известен','ISSUE signed_qty=-99999','1. В транзакции попытаться списать сверх остатка. 2. Проверить отказ и откат.','Триггер/ограничение отклоняет; движение не сохранено.')
def _():
 n=scalar('select count(*) from stock_movements')
 try:sql("insert into stock_movements(item_id,movement_kind,signed_qty,unit_cost,performed_by) values(4,'ISSUE',-99999,160,6)")
 except psycopg.Error as e:check(e.sqlstate in ['P0001','23514'],'Отказ бизнес-ограничения '+str(e.sqlstate))
 else:check(False,'Списание сверх остатка разрешено')
 check(scalar('select count(*) from stock_movements')==n,'Движение откатилось')
@case('TC-046','Сезонный тариф и расчёт по ночам','FE-10 FE-15 UC-18 FR-2.3.1 BR-3.5.1','UC-18: B','Менеджер гостиницы 1; TR-1','База=5000; сезон 23–24.11=6000; бронь 22–25.11','1. Сохранить тариф. 2. Забронировать номер 2. 3. Проверить 5000+6000+6000.','Стоимость трёх ночей 17000; правила сохранены.')
def _():
 d={'name':'Гибкий ЛР8','category':'Стандарт','price':5000,'refundable':True,'prepay':30,'dynamicRule':'Без корректировки','seasonFrom':str(TODAY+timedelta(days=4)),'seasonTo':str(TODAY+timedelta(days=5)),'seasonPrice':'6000'};ctx['tariffdata']=d;cmd('manager','tariff','TR-1',d);br=new_booking(2,TODAY+timedelta(days=3),TODAY+timedelta(days=6));ctx['seasonbr']=br;check(float(scalar('select price_total from reservation_rooms where reservation_room_id=%s',(rid(br),)))==17000,'Сумма по ночам 17000')
@case('TC-047','Недопустимые границы тарифа','UC-18 FR-2.3.1','UC-18: A-неверные параметры','Действующий TR-1','prepay=101; seasonFrom позднее seasonTo','1. Сохранить предоплату 101%. 2. Передать перевёрнутый сезон.','Оба запроса отклонены 400.')
def _():
 cmd('manager','tariff','TR-1',{**ctx['tariffdata'],'prepay':101},400);cmd('manager','tariff','TR-1',{**ctx['tariffdata'],'seasonFrom':str(TODAY+timedelta(days=12))},400)
@case('TC-048','История двух изменений тарифа в один день','FR-2.3.2','UC-18: A-повторное изменение','Тариф уже изменён TC-046 в текущие операционные сутки','Изменить базовую цену 5000→5100 в ту же дату','1. Запомнить число версий. 2. Повторно изменить тариф. 3. Сверить сохранность предыдущей цены в истории.','История сохраняет обе последовательные цены и автора каждого изменения.')
def _():
 n=scalar('select count(*) from tariff_versions where tariff_id=1');cmd('manager','tariff','TR-1',{**ctx['tariffdata'],'price':5100});m=scalar('select count(*) from tariff_versions where tariff_id=1');check(m>n,'Новая версия должна сохранять предыдущую цену; число версий '+str(n)+' → '+str(m))
 history=sql('select nightly_price,changed_by,superseded_at is null from tariff_versions where tariff_id=1 and valid_from=%s order by version_id',(TODAY,),one=False)
 check(history==[(5000,3,False),(5100,3,True)],'Обе цены и автор сохранены, действует только последняя')
 return f'Версии {n} → {m}; 5000 и 5100 RUB с автором 3; действующая цена 5100 RUB.'
@case('TC-049','Просмотр лояльности и реестр баллов','FR-2.3.7 UC-07 FE-13','UC-07: B (чтение)','Гость авторизован; тестовая копия','Две операции лояльности +100 и -30','1. Записать тестовые операции реестра. 2. Прочитать гостевое состояние. 3. Сопоставить баланс.','Баланс равен 70; операции не теряются.')
def _():
 sql("insert into loyalty_ledger(guest_id,entry_kind,points,reason) values(1,'EARN',100,'ЛР8'),(1,'SPEND',-30,'ЛР8')");s=req('guest','GET','/api/state',expected=200).json()['state'];check(scalar('select sum(points) from loyalty_ledger where guest_id=1')==70,'Баланс реестра 70');check(sum(x['points'] for x in s['loyalty'])==70,'Сумма операций DTO равна 70');return 'В API две операции +100 и -30, баланс 70; автоматическое начисление и списание через UI здесь не проверены.'
@case('TC-050','Создание сотрудника, блокировка и отзыв сессии','FR-2.1.4 UC-26','UC-26: B-блокировка','Системный администратор авторизован','lr8.staff@example.test; role=manager; гостиница с идентификатором 1','1. Создать сотрудника. 2. Войти. 3. Заблокировать. 4. Проверить старую сессию. 5. Активировать.','Сотрудник создан; после блокировки сессия 401; повторная активация сохраняет историю.')
def _():
 cmd('admin','new-user','',{'name':'Сотрудник ЛР8','email':'lr8.staff@example.test','password':PASSWORD,'role':'manager','hotel':scalar('select name from hotels where hotel_id=1')});uid=scalar("select user_id from users where email='lr8.staff@example.test'");clients['temp']=TestClient(app.app);r=req('temp','POST','/api/auth/login',{'email':'lr8.staff@example.test','password':PASSWORD},200);csrf['temp']=r.json()['csrf'];cmd('admin','toggle-user',f'U-{uid}');req('temp','GET','/api/auth/me',expected=401);cmd('admin','toggle-user',f'U-{uid}');check(scalar('select active from users where user_id=%s',(uid,)),'Пользователь снова активен')
@case('TC-051','Объединение прав нескольких ролей','FR-2.1.3','UC-26: A-совмещение ролей','Менеджер гостиницы 1 имеет вторую роль HOUSEKEEPER','Дополнительное назначение user=3; role=HOUSEKEEPER; hotel=1','1. Назначить вторую роль в тестовой БД. 2. Создать уборку от менеджера.','Действие разрешено по объединению ролей (200).')
def _():
 sql("insert into role_assignments(user_id,hotel_id,role_code) values(3,1,'HOUSEKEEPER')");r=cmd('manager','new-cleaning','',{'room':'2','assignee':NAMES['housekeeping'],'type':'Плановая','priority':'Обычный'},expected=None);check(r.status_code==200,'При второй роли HOUSEKEEPER ожидается 200, получено '+str(r.status_code))
 sql("insert into role_assignments(user_id,hotel_id,role_code) values(3,2,'HOTEL_MANAGER')")
 cmd('manager','new-cleaning','',{'room':'7','assignee':NAMES['housekeeping'],'type':'Плановая','priority':'Обычный'},403)
 scoped=req('manager','GET','/api/state',expected=200,headers={'X-Contour-Role':'housekeeping'}).json()
 check({h['id'] for h in scoped['state']['hotels']}=={1},'Для HOUSEKEEPER доступна только гостиница 1')
 req('manager','GET','/api/state',expected=403,headers={'X-Contour-Role':'admin'})
 check_id=scalar("select max(housekeeping_id) from housekeeping_tasks where room_id=2")
 cmd('manager','cleaning-status',f'HK-{check_id}',{'status':'DONE'})
 return 'Уборка в гостинице 1 – HTTP 200; в гостинице 2 – HTTP 403, несмотря на отдельную роль менеджера в ней.'
@case('TC-052','Пароли хранятся в виде хешей','NFR-4.4.5','Безопасность: хранение','В тестовой БД установлен известный пароль','Пароль тестового стенда','1. Прочитать password_hash. 2. Проверить Argon2 и отсутствие открытого пароля.','Argon2id-хеш; проверка пароля успешна; значение отличается от пароля.')
def _():
 h=scalar('select password_hash from users where user_id=1');check(h.startswith('$argon2id$') and h!=PASSWORD,'Argon2id вместо пароля');check(database.passwords.verify(h,PASSWORD),'Хеш проверяет пароль');return 'Argon2id подтверждён; сам хеш в журнал не включён.'
@case('TC-053','Окончание сессии после 30 минут бездействия','NFR-4.4.7','Безопасность: граничный','Сотрудник авторизован','Сдвинуть expires_at тестовой сессии на 31 минуту от создания при нормативе 30 минут','1. Создать сессию. 2. Проверить её срок относительно now().','Сессия персонала по умолчанию ограничена 30 минутами бездействия.')
def _():
 hours=scalar('select max(extract(epoch from(expires_at-created_at))/3600) from app_security.sessions where user_id=2')
 sql("update app_security.sessions set created_at=now()-interval '31 minutes',last_seen_at=now()-interval '29 minutes',expires_at=now()+interval '449 minutes' where user_id=2 and revoked_at is null")
 req('reception','GET','/api/auth/me',expected=200)
 check(scalar("select last_seen_at>now()-interval '1 minute' from app_security.sessions where user_id=2 and revoked_at is null"),'Активность продлила интервал')
 sql("update app_security.sessions set created_at=now()-interval '31 minutes',last_seen_at=now()-interval '31 minutes',expires_at=now()+interval '449 minutes' where user_id=2 and revoked_at is null")
 r=req('reception','GET','/api/auth/me');check(r.status_code==401,'После моделирования 31 минуты бездействия ожидается 401, получено '+str(r.status_code)+'; исходный срок сессии '+str(round(float(hours),2))+' ч')
 r=req('reception','POST','/api/auth/login',{'email':EMAILS['reception'],'password':PASSWORD},200)
 csrf['reception']=r.json()['csrf']
 return '29 минут: HTTP 200 и обновление last_seen_at; 31 минута: HTTP 401 при будущем expires_at.'
@case('TC-054','Ночной аудит при кассовом расхождении','UC-20 FR-2.6.8 BR-3.3.11 NFR-4.3.6 FE-22','UC-20: B→A1','Открыт день NA-1','actualCash=0 при ненулевой учётной кассе; verified=true','1. Проверить аудит с нулевой кассой. 2. Попытаться закрыть день. 3. Сверить состояние.','Расхождение показано; закрытие 409; день остаётся OPEN; результат сохранён.')
def _():
 r=req('accountant','POST','/api/audits/NA-1/check',{'data':{'actualCash':0}},200).json();ctx['audit']=r;cmd('accountant','close-day','NA-1',{'actualCash':0,'verified':True},409);check(scalar('select status from operational_days where day_id=1')!='CLOSED','День не закрыт');return str(r)
@case('TC-055','Успешный аудит, суточное начисление и следующие сутки','UC-20 BR-3.1.9 FR-2.6.3 NFR-4.3.2','UC-20: B (ручной запуск локальной части)','Гостиница 3; чистый открытый день; новый гость проживает','room=10; 18–20.11; одна ночь по тарифу 8900? цена берётся из БД; касса 0','1. Создать бронь и заезд гостиницы 3 через расширенную тестовую область стойки. 2. Закрыть день 3. 3. Сверить начисление, снимок и следующие сутки.','День CLOSED; одна суточная проводка; следующий день OPEN; гостиницы 1 и 2 не закрыты.')
def _():
 # fixture: temporary staff scope extension in the isolated copy only
 sql("insert into role_assignments(user_id,hotel_id,role_code) values(2,3,'RECEPTIONIST')")
 br=new_booking(10);cmd('reception','check-in',br,{'documentType':'Паспорт РФ','documentNumber':'TEST-LR8-0003','verified':True});ctx['auditbr']=br
 r=req('accountant','POST','/api/audits/NA-3/check',{'data':{'actualCash':0}},200).json();ctx['audit3']=r
 cmd('accountant','close-day','NA-3',{'actualCash':0,'verified':True});check(scalar('select status from operational_days where day_id=3')=='CLOSED','День CLOSED');check(scalar("select count(*) from folio_entries where folio_id=%s and operation_kind='LODGING' and service_date=%s",(folio(br),TODAY))==1,'Одна суточная проводка');check(scalar("select count(*) from operational_days where hotel_id=3 and business_date=%s and status='OPEN'",(TODAY+timedelta(days=1),))==1,'Следующие сутки OPEN');check(scalar("select count(*) from operational_days where hotel_id in (1,2) and status='CLOSED'")==0,'Остальные гостиницы не закрыты')
@case('TC-056','Повторное закрытие дня не дублирует начисления','UC-20 NFR-4.3.2','UC-20: A-повтор','Закрыт день 3','Новый UUID; NA-3; actualCash=0','1. Повторить закрытие. 2. Проверить число суточных проводок.','409; повторного начисления нет.')
def _():
 n=scalar("select count(*) from folio_entries where operation_kind='LODGING'");cmd('accountant','close-day','NA-3',{'actualCash':0,'verified':True},409);check(scalar("select count(*) from folio_entries where operation_kind='LODGING'")==n,'Начисления не повторены')
@case('TC-057','Отчёт по закрытым суткам и формулы KPI','UC-21 FR-2.6.3 FR-2.6.4 BR-3.5.7 BR-3.5.8 BR-3.5.9 FE-18 FE-21','UC-21: B','Гостиница 3 закрыла 18.11','start=end=2026-11-18; управляющий сетью','1. Получить отчёт. 2. Сравнить выручку с суточным начислением. 3. Проверить ADR и RevPAR.','Все гостиницы доступны; KPI равны независимому расчёту по выручке, проданным и доступным номерам.')
def _():
 r=req('network','GET',f'/api/reports?start={TODAY}&end={TODAY}',expected=200).json();h=next(x for x in r['hotels'] if x['id']==3);revenue=float(scalar("select sum(signed_amount) from folio_entries where folio_id=%s and operation_kind='LODGING' and service_date=%s",(folio(ctx['auditbr']),TODAY)));rooms=scalar('select count(*) from rooms where hotel_id=3');check(float(h['revenue'])==revenue,'Выручка равна начислению');check(abs(float(h['occupancy'])-100/rooms)<0.011,'Загрузка=занятые/доступные ×100');check(abs(float(h['adr'])-revenue)<0.011,'ADR=выручка/1');check(abs(float(h['revpar'])-revenue/rooms)<0.011,'RevPAR=выручка/номера');return str(h)
@case('TC-058','Недопустимый период и роль отчёта','UC-21 FR-2.1.2','UC-21: A-период/права','Авторизованы network и guest','start=2026-11-20; end=2026-11-18','1. Запросить обратный период. 2. Запросить отчёт от гостя.','400 для периода; 403 для гостя.')
def _():
 req('network','GET','/api/reports?start=2026-11-20&end=2026-11-18',expected=400);req('guest','GET','/api/reports?start=2026-11-18&end=2026-11-18',expected=403)
@case('TC-059','Неявка и освобождение номера','UC-20','UC-20: подпоток no-show','В гостинице 2 неоплаченная бронь на текущие сутки; интеграционные очереди отсутствуют','room=7; 18–20.11; без заезда; NA-2; касса 0','1. Создать бронь. 2. Закрыть сутки гостиницы 2. 3. Проверить NO_SHOW и отсутствие активного резерва.','Размещение NO_SHOW; доступность освобождена; новые сутки открыты.')
def _():
 br=new_booking(7);ctx['noshow']=br;cmd('accountant','close-day','NA-2',{'actualCash':0,'verified':True});check(scalar('select status from reservation_rooms where reservation_room_id=%s',(rid(br),))=='NO_SHOW','Неявка NO_SHOW');return br
@case('TC-060','Изменение финансов закрытого дня запрещено','BR-3.2.16','Финансы: отрицательный','Суточная проводка гостиницы 3; день закрыт','Изменить signed_amount на +1','1. Попытаться изменить исходную проводку. 2. Проверить отказ и исходную сумму.','БД отклоняет прямое изменение закрытой операции.')
def _():
 row=sql("select entry_id,signed_amount from folio_entries where folio_id=%s and operation_kind='LODGING' and service_date=%s",(folio(ctx['auditbr']),TODAY))
 try:sql('update folio_entries set signed_amount=signed_amount+1 where entry_id=%s',(row[0],))
 except psycopg.Error as e:check(e.sqlstate in ['P0001','23514'],'Отказ '+str(e.sqlstate))
 else:check(False,'Закрытая проводка изменена')
 check(scalar('select signed_amount from folio_entries where entry_id=%s',(row[0],))==row[1],'Сумма не изменена')
@case('TC-061','Аудит действий с автором и объектом','FR-2.6.1 NFR-4.4.9','UC-26: B-журнал','Выполнены финансовые и административные команды','actor=7; entity_type=ui_command','1. Сверить записи команд и журнал административного состояния.','Есть записи с автором, временем и типом действия; журнал доступен администратору.')
def _():
 check(scalar("select count(*) from audit_events where actor_user_id=7 and entity_type='ui_command'")>0,'Команды бухгалтера зарегистрированы');s=req('admin','GET','/api/state',expected=200).json()['state'];check(len(s['events'])>0,'Журнал выдан администратору')
@case('TC-062','Состояние интеграционной очереди','NFR-4.7.5 NFR-4.7.4','UC-25: B-диагностика (чтение)','Внешние провайдеры не подключены','GET /api/state от администратора','1. Получить состояние. 2. Сверить интеграции с v_integration_health.','Данные соответствуют представлению; реальный обмен не подтверждается.')
def _():
 s=req('admin','GET','/api/state',expected=200).json()['state'];n=scalar('select count(*) from v_integration_health');check(len(s['integrations'])==n,'Число строк соответствует БД');return f'{n} строк; пустая очередь не доказывает работоспособность внешних адаптеров.'
@case('TC-063','Выход отзывает сессию','NFR-4.4.1','Аутентификация: B-выход','Гость вошёл','POST logout с CSRF','1. Выйти. 2. Прочитать /api/auth/me.','200 на выход; 401 после выхода.')
def _():
 req('guest','POST','/api/auth/logout',{},200);req('guest','GET','/api/auth/me',expected=401)
@case('TC-064','Внешний ключ предотвращает осиротевшую уборку','NFR-4.3.2','Целостность: отрицательный','Нет номера 999999','housekeeping_tasks.room_id=999999','1. Вставить задание с отсутствующим номером. 2. Проверить откат.','SQLSTATE 23503; задание не создано.')
def _():
 n=scalar('select count(*) from housekeeping_tasks')
 try:sql("insert into housekeeping_tasks(room_id,assigned_to,task_type) values(999999,4,'DAILY')")
 except psycopg.Error as e:check(e.sqlstate=='23503','FK SQLSTATE '+str(e.sqlstate))
 else:check(False,'Несуществующий номер принят')
 check(scalar('select count(*) from housekeeping_tasks')==n,'Осиротевших заданий нет')
@case('TC-065','Каталог гостиниц, категорий и уникальность номеров','FR-2.2.1 FR-2.2.2 FR-2.2.3 BR-3.1.1 FE-2 UC-17','UC-17: B-чтение','Тестовая копия исходных справочников','3 гостиницы; 10 номеров; 7 категорий','1. Проверить часовые пояса, адреса и локальные времена. 2. Проверить вместимость и связь номеров. 3. Исключить дубликаты номера внутри гостиницы.','Обязательные поля и действующие связи присутствуют; дубликатов нет.')
def _():
 check(scalar("select count(*) from hotels where address is null or timezone is null or check_in_time is null or check_out_time is null")==0,'Адрес, часовой пояс и локальные времена заполнены');check(scalar('select count(*) from rooms r join room_categories c using(category_id) where r.hotel_id<>c.hotel_id or c.capacity<1')==0,'Категория соответствует гостинице; вместимость положительная');check(scalar('select count(*) from (select hotel_id,room_number,count(*) from rooms group by 1,2 having count(*)>1) x')==0,'Дубликатов номеров в гостинице нет')
@case('TC-066','История изменения статуса номера','FR-2.2.4 FR-2.2.5 FR-2.6.1 UC-12 FE-7 UC-17','UC-12: B','Свободный номер 2; менеджер гостиницы 1','READY → OUT_OF_SERVICE → READY','1. Изменить статус дважды. 2. Прочитать историю и автора.','Сохранены две новые записи истории с автором и временем.')
def _():
 n=scalar('select count(*) from room_status_history where room_id=2');cmd('manager','room-status','2',{'status':'OUT_OF_SERVICE'});cmd('manager','room-status','2',{'status':'READY'});check(scalar('select count(*) from room_status_history where room_id=2')==n+2,'Добавлены две записи истории');return 'Проверена история эксплуатационного статуса; история изменения категории отдельным действием не проверена.'
@case('TC-067','Изменение профиля и Unicode','FR-2.1.6 NFR-4.6.4 FE-8','UC-07: B-профиль','Гость повторно вошёл','name=Тестовый гость Ёжик 李; phone=+79990000123','1. Войти гостем. 2. Изменить контактные данные. 3. Прочитать профиль и БД.','Кириллица, ё и иероглиф сохранены без потерь; телефон изменён.')
def _():
 r=req('guest','POST','/api/auth/login',{'email':EMAILS['guest'],'password':PASSWORD},200);csrf['guest']=r.json()['csrf'];cmd('guest','profile','',{'name':'Тестовый гость Ёжик 李','email':EMAILS['guest'],'phone':'+79990000123'});r=req('guest','GET','/api/auth/me',expected=200).json();check(r['account']['name']=='Тестовый гость Ёжик 李' and r['account']['phone']=='+79990000123','Unicode и телефон возвращены без потерь');return 'Контакты сохранены. Полнота истории критичных изменений отдельным тестом не подтверждена.'
@case('TC-068','Уборку нельзя закрыть без результата и исполнителя','BR-3.2.7 FR-2.4.1 FE-17','UC-13: A-нет результата','Прямой контроль ограничений PostgreSQL','Номер 2; task_type=DAILY; status=DONE; result=null; assigned_to=null','1. Попытаться сохранить некорректное завершённое задание. 2. Проверить откат.','SQLSTATE 23514; число заданий не увеличилось.')
def _():
 n=scalar('select count(*) from housekeeping_tasks')
 try:sql("insert into housekeeping_tasks(room_id,task_type,status,completed_at) values(2,'DAILY','DONE',now())")
 except psycopg.Error as e:check(e.sqlstate=='23514','CHECK SQLSTATE '+str(e.sqlstate))
 else:check(False,'Некорректная уборка сохранена')
 check(scalar('select count(*) from housekeeping_tasks')==n,'Задание не сохранено')
@case('TC-069','Истёкшая сессия отклонена сервером','NFR-4.4.7 NFR-4.4.1','Аутентификация: A-срок истёк','Гость вошёл; его expires_at меняется только в тестовой копии','expires_at=now()-1 second; user_id=1','1. Установить срок сессии в прошлом. 2. GET /api/auth/me.','HTTP 401. Проверка бездействия и настройки 30 минут в этот тест не входят.')
def _():
 sql("update app_security.sessions set expires_at=now()-interval '1 second' where user_id=1 and revoked_at is null");req('guest','GET','/api/auth/me',expected=401)
@case('TC-070','Граница минимального складского остатка в представлении','FR-2.4.4 BR-3.4.5','Склад: граничный, чтение','Складская позиция ST-4; доступно представление остатков','Текущий остаток и minimum_qty ST-4','1. Получить поля v_stock_balances. 2. Сопоставить расчёт остатка с суммой движений.','Представление показывает фактическую сумму движений; уведомление при минимуме этим тестом не подтверждается.')
def _():
 rows=sql('select quantity,min_qty,requires_replenishment from v_stock_balances where item_id=4',one=False);check(len(rows)==1,'Одна позиция в представлении');check(rows[0][0]==scalar('select coalesce(sum(signed_qty),0) from stock_movements where item_id=4'),'Остаток равен сумме движений');check(rows[0][2]==(rows[0][0]<=rows[0][1]),'Признак пополнения соответствует границе минимума');return 'Количество, минимум и признак пополнения: '+str(rows[0])
@case('TC-071','Понятная предметная ошибка без SQL и секрета','NFR-4.1.2','Ошибки: отрицательный','Сотрудник авторизован','new-booking: people=21; room=2','1. Передать количество выше предела модели. 2. Проверить сообщение.','Отказ 400, русскоязычная причина, отсутствие SQL и строки подключения.')
def _():
 r=cmd('reception','new-booking','2',booking_data(TODAY+timedelta(days=60),people=21),400);m=r.json()['detail'];check('Проверьте' in m and 'SELECT ' not in m and 'password=' not in m,'Понятная ошибка без SQL/секрета');return m
@case('TC-072','Технический health и защитные заголовки','NFR-4.7.4','Эксплуатация: локальная диагностика','Приложение запущено в TestClient','GET /api/health; HTTP response headers','1. Выполнить health. 2. Проверить no-store и nosniff.','Доступны статус БД и счётчики схемы; API запрещает кэширование. Метрики очередей и времени ответа отдельно не подтверждены.')
def _():
 r=req(None,'GET','/api/health',expected=200);check(r.headers.get('cache-control')=='no-store','API no-store');check(r.headers.get('x-content-type-options')=='nosniff','nosniff')

@case('TC-182','Продление активного проживания и расчёт цены','FE-6 FR-2.2.6 FR-2.3.5 BR-3.5.1',
      'UC-10: продление','Заезд оформлен, счёт открыт; две применимые версии тарифа',
      'Две дополнительные ночи','Выбрать новую дату. Проверить цены, идентификаторы, права, журнал и повтор команды.',
      'Даты и сумма изменены в исходном размещении. Заезд, счёт и прежние цены сохранены.')
def _():
 hotel=scalar("insert into hotels(name,address) values('Тест продления','Тестовый адрес') returning hotel_id")
 category=scalar("insert into room_categories(hotel_id,name,capacity) values(%s,'Стандарт',2) returning category_id",(hotel,))
 room=scalar("insert into rooms(hotel_id,category_id,room_number) values(%s,%s,'101') returning room_id",(hotel,category))
 tariff=scalar("insert into tariffs(hotel_id,category_id,name,base_price) values(%s,%s,'Стандарт',4800) returning tariff_id",(hotel,category))
 day_id=scalar('insert into operational_days(hotel_id,business_date) values(%s,%s) returning day_id',(hotel,TODAY))
 first=TODAY-timedelta(days=1)
 second=TODAY+timedelta(days=1)
 end=TODAY+timedelta(days=2)
 csrf['guest']=req('guest','POST','/api/auth/login',{'email':EMAILS['guest'],'password':PASSWORD},200).json()['csrf']
 br=new_booking(room,TODAY,second)
 data={'checkout':str(end)}
 cmd('reception','extend-stay',br,data,403)
 sql("insert into role_assignments(user_id,hotel_id,role_code) values(2,%s,'RECEPTIONIST')",(hotel,))
 cmd('reception','extend-stay',br,data,409)
 cmd('reception','check-in',br,{'documentType':'Паспорт РФ','documentNumber':'TEST-EXT-0001','verified':True})
 # Имитируем наступление первоначальной даты выезда и сохраняем исходную цену.
 sql("""update reservation_rooms set date_from=%s,date_to=%s,
         nightly_prices=jsonb_build_array(jsonb_build_object('date',%s::date,'price',4800))
         where reservation_room_id=%s""",(first,TODAY,first,rid(br)))
 sql("update stays set checkin_details=jsonb_set(checkin_details,'{calendar_date}',to_jsonb(%s::date)) where reservation_room_id=%s",(first,rid(br)))
 sql("""insert into tariff_versions(tariff_id,valid_from,valid_to,nightly_price,pricing_policy)
        values(%s,%s,%s,5300,'{}'),(%s,%s,%s,6400,jsonb_build_object('seasonFrom',%s::date,'seasonTo',%s::date,'seasonPrice',6800))""",
     (tariff,TODAY,second,tariff,second,end,second,second))
 saved=sql("""select reservation_id,stay_id,folio_id,checked_in_at from reservation_rooms
              join stays using(reservation_room_id) join folios using(reservation_room_id) where reservation_room_id=%s""",(rid(br),))
 cmd('guest','extend-stay',br,data,403)
 cmd('reception','extend-stay',br,{'checkout':str(TODAY)},400)
 key=uuid.uuid4()
 cmd('reception','extend-stay',br,data,200,key)
 cmd('reception','extend-stay',br,data,200,key)
 row=sql("""select reservation_id,stay_id,folio_id,checked_in_at,date_to,price_total,nightly_prices
            from reservation_rooms join stays using(reservation_room_id) join folios using(reservation_room_id)
            where reservation_room_id=%s""",(rid(br),))
 check(row[:4]==saved and row[4:6]==(end,16900),'Исходные бронь, проживание и счёт; итог 16900 RUB')
 check([(x['date'],x['price']) for x in row[6]]==[(str(first),4800),(str(TODAY),5300),(str(second),6800)],'Исходная, действующая и сезонная цены')
 events=sql("""select actor_user_id,details from audit_events where hotel_id=%s
               and entity_id=%s and action='EXTEND_STAY'""",(hotel,rid(br)),one=False)
 check(len(events)==1 and events[0][0]==2 and events[0][1]['stay_id']==saved[1]
       and events[0][1]['old_checkout']==str(TODAY) and events[0][1]['new_checkout']==str(end),'Одно событие с автором и обеими датами')
 check(scalar("select count(*) from reservation_rooms where room_id=%s",(room,))==1,'Вторая бронь не создана')
 ctx['extension']=(br,room,hotel,day_id,first,second,end,saved)
 return 'HTTP 200; прежняя ночь 4800 RUB, дополнительные 5300 и 6800 RUB, всего 16900 RUB. Бронь, проживание и счёт сохранены. Повтор команды: одно событие EXTEND_STAY; гость и сотрудник без доступа: HTTP 403.'

@case('TC-183','Продление при занятом или выведенном из эксплуатации номере','FE-6 BR-3.2.1 BR-3.2.8',
      'UC-10: отказ в продлении','Активное проживание, следующая бронь начинается в текущую дату выезда',
      'Дата выезда позже начала следующей брони','Попытаться продлить при пересечении и при блокировке. Сверить состояние.',
      'Два отказа с пояснениями. Дата, цена и журнал успешных продлений сохранены.')
def _():
 br,room,hotel,_,_,_,end,_=ctx['extension']
 after=end+timedelta(days=1)
 new_booking(room,end,after)
 def state():
  return sql("select date_to,price_total,nightly_prices from reservation_rooms where reservation_room_id=%s",(rid(br),))
 original=state()
 request={'checkout':str(after)}
 result=cmd('reception','extend-stay',br,request,409).json()
 check('уже занят' in result['detail'] and state()==original,'Пересечение распознано, данные сохранены')
 sql("update rooms set operational_status='OUT_OF_SERVICE' where room_id=%s",(room,))
 blocked=cmd('reception','extend-stay',br,request,409).json()
 check('выведен из эксплуатации' in blocked['detail'] and state()==original,'Эксплуатационная блокировка распознана, данные сохранены')
 sql("update rooms set operational_status='READY' where room_id=%s",(room,))
 check(scalar("select count(*) from audit_events where entity_id=%s and action='EXTEND_STAY'",(rid(br),))==1,'Отказы не создали событий успешной операции')
 return 'HTTP 409 в обоих случаях. Дата, детализация и сумма сохранены; зарегистрировано только одно успешное продление.'

@case('TC-184','Ночной аудит и окончательный расчёт после продления','FE-6 UC-20 BR-3.5.1',
      'UC-10: расчёт за продлённое проживание','Проживание продлено, существующий счёт открыт',
      '5300 RUB в операционные сутки, итог 16900 RUB','Закрыть текущие сутки, попытаться выехать с долгом, оплатить и оформить выезд.',
      'Суточная проводка создана один раз, итог включает все ночи, исходный счёт закрывается с нулевым балансом.')
def _():
 br,room,hotel,day_id,first,second,end,saved=ctx['extension']
 folio_id=saved[2]
 cmd('accountant','close-day',f'NA-{day_id}',{'actualCash':0,'verified':True},200)
 def lodging():
  return sql("""select service_date,signed_amount from folio_entries where folio_id=%s and operation_kind='LODGING'
                order by service_date""",(folio_id,),one=False)
 check(lodging()==[(TODAY,5300)],'Аудит провёл добавленную ночь по сохранённой цене')
 cmd('accountant','close-day',f'NA-{day_id}',{'actualCash':0,'verified':True},409)
 cmd('reception','check-out',br,{'verified':True},409)
 cmd('accountant','payment',br,{'amount':'16900','method':'Банковская карта'})
 cmd('reception','check-out',br,{'verified':True})
 check(lodging()==[(first,4800),(TODAY,5300),(second,6800)],'Выезд дополнил проводки без повтора суточного начисления')
 check(sql("select status,(select sum(signed_amount) from folio_entries where folio_id=f.folio_id) from folios f where folio_id=%s",(folio_id,))==('CLOSED',0),'Тот же счёт закрыт с нулевым балансом')
 check(sql("select stay_id,status from stays where reservation_room_id=%s",(rid(br),))==(saved[1],'CLOSED'),'Закрыта исходная запись проживания')
 return 'Аудит начислил 5300 RUB. После оплаты 16900 RUB закрыты тот же счёт и проживание. Три ночи по одной проводке, баланс 0 RUB.'

with TestClient(app.app) as life:
    anon=TestClient(app.app)
    clients.update({role:TestClient(app.app) for role in ROLES})
    for task in tasks:
        if "--targeted" not in sys.argv or task.case_id in (
            "TC-003","TC-005","TC-011","TC-030","TC-031","TC-046","TC-048","TC-051","TC-053"
        ):
            task()
    for client in clients.values():
        client.close()
    anon.close()

counts=Counter(r['status'] for r in results)
lines=[f'Интеграционные испытания | {TODAY:%d.%m.%Y} | PostgreSQL {scalar("show server_version")}',
       f'Проверено {len(results)}: PASS {counts["PASS"]}, FAIL {counts["FAIL"]}. Не проверено: {184-len(results)}.',
       'Запись выполнялась в отдельной базе.']
for item in results:
    detail=item['actual']
    if item['id']=='TC-001':
        detail='HTTP 200; подключена отдельная БД; 31 предметная таблица; 7 представлений.'
    elif item['id']=='TC-054' and item['status']=='PASS':
        audit=ctx['audit']
        detail=f"Учётная касса {audit['expectedCash']} RUB, фактическая 0 RUB; ответ 409, сутки остались открыты." 
    lines.append(f'{item["id"]} {item["status"]} | {item["title"]} | {detail}')
lines.extend(['','Проверка процедур и SQL',*(f'{i} {s} | {t}' for i,s,t in db_evidence),
              '','Планы запросов (10 номеров; 6000 синтетических складских движений, затем откат)','',*plans])
if report:
    Path(report).write_text('\n'.join(lines)+'\n',encoding='utf-8')
print(counts)
if counts['PASS'] != len(results):
    raise SystemExit(1)
