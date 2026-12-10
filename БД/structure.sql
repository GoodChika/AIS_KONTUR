--
-- PostgreSQL database dump
--

\restrict rnsYPKGI1TzWgB3lEib0m7NSeJgulTUZE0aTxJrxC2go9vTbhIbbcqzQQ9LIH80

-- Dumped from database version 18.4
-- Dumped by pg_dump version 18.4

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: app_security; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA app_security;


--
-- Name: hotel_labs; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA hotel_labs;


--
-- Name: btree_gist; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;


--
-- Name: EXTENSION btree_gist; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION btree_gist IS 'support for indexing common datatypes in GiST';


--
-- Name: accrue_lodging_for_day(bigint, date); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.accrue_lodging_for_day(p_hotel_id bigint, p_day date) RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE stay_row record;
DECLARE nightly numeric(14,2);
DECLARE account_id bigint;
DECLARE n integer := 0;
BEGIN
 FOR stay_row IN SELECT rr.reservation_room_id,rr.tariff_id,rr.nightly_prices,rr.currency
  FROM stays s JOIN reservation_rooms rr ON rr.reservation_room_id=s.reservation_room_id
    JOIN rooms r ON r.room_id=rr.room_id
  WHERE r.hotel_id=p_hotel_id AND s.status='ACTIVE'
    AND rr.date_from<=p_day AND rr.date_to>p_day
  FOR UPDATE OF rr LOOP
  SELECT folio_id INTO account_id FROM folios
  WHERE reservation_room_id=stay_row.reservation_room_id AND status='OPEN';
  IF account_id IS NULL THEN CONTINUE; END IF;
  IF EXISTS(SELECT 1 FROM folio_entries
     WHERE folio_id=account_id AND operation_kind='LODGING' AND service_date=p_day)
     THEN CONTINUE; END IF;
  SELECT (x->>'price')::numeric INTO nightly
    FROM jsonb_array_elements(stay_row.nightly_prices) AS x
    WHERE x->>'date'=p_day::text LIMIT 1;
  IF nightly IS NULL THEN
   SELECT nightly_price INTO nightly FROM tariff_versions
    WHERE tariff_id=stay_row.tariff_id AND superseded_at IS NULL AND valid_from<=p_day AND valid_to>p_day
    LIMIT 1;
  END IF;
  IF nightly IS NULL THEN
   SELECT base_price INTO nightly FROM tariffs WHERE tariff_id=stay_row.tariff_id;
  END IF;
  IF nightly>0 THEN
   INSERT INTO folio_entries(folio_id,operation_kind,signed_amount,currency,service_date,reason)
   VALUES(account_id,'LODGING',nightly,stay_row.currency,p_day,'Суточное начисление');
   n:=n+1;
  END IF;
 END LOOP;
 RETURN n;
END $$;


--
-- Name: open_operational_day(bigint, date, bigint); Type: PROCEDURE; Schema: hotel_labs; Owner: -
--

CREATE PROCEDURE hotel_labs.open_operational_day(IN p_hotel_id bigint, IN p_business_date date, INOUT p_day_id bigint DEFAULT NULL::bigint)
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'hotel_labs'
    AS $$
DECLARE
    v_timezone text;
BEGIN
    SELECT timezone INTO STRICT v_timezone FROM hotels
    WHERE hotel_id = p_hotel_id AND active;
    IF p_business_date IS DISTINCT FROM (statement_timestamp() AT TIME ZONE v_timezone)::date THEN
        RAISE EXCEPTION 'Дата открытия должна совпадать с текущей датой гостиницы'
            USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(7007, p_hotel_id::integer);
    SELECT day_id INTO p_day_id FROM operational_days
    WHERE hotel_id = p_hotel_id AND business_date = p_business_date;
    IF NOT FOUND THEN
        INSERT INTO operational_days (hotel_id, business_date)
        VALUES (p_hotel_id, p_business_date)
        ON CONFLICT (hotel_id, business_date) DO NOTHING
        RETURNING day_id INTO p_day_id;

        IF p_day_id IS NULL THEN
            SELECT day_id INTO STRICT p_day_id FROM operational_days
            WHERE hotel_id = p_hotel_id AND business_date = p_business_date;
        END IF;
    END IF;
END;
$$;


--
-- Name: process_no_shows(bigint, date); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.process_no_shows(p_hotel_id bigint, p_day date) RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE candidate record;
DECLARE penalty numeric(14,2);
DECLARE account_id bigint;
DECLARE processed integer := 0;
BEGIN
 FOR candidate IN
   SELECT z.reservation_room_id,z.reservation_id,z.price_total,z.currency,t.no_show_percent
   FROM hotel_labs.reservation_rooms z
   JOIN hotel_labs.rooms r ON r.room_id=z.room_id
   JOIN hotel_labs.tariffs t ON t.tariff_id=z.tariff_id
   WHERE r.hotel_id=p_hotel_id AND z.status='CONFIRMED' AND z.date_from<=p_day
     AND NOT EXISTS(SELECT 1 FROM hotel_labs.stays s WHERE s.reservation_room_id=z.reservation_room_id)
   FOR UPDATE OF z
 LOOP
   penalty:=ROUND(candidate.price_total*candidate.no_show_percent/100,2);
   SELECT folio_id INTO account_id FROM hotel_labs.folios
     WHERE reservation_room_id=candidate.reservation_room_id;
   UPDATE hotel_labs.reservation_rooms SET status='NO_SHOW'
     WHERE reservation_room_id=candidate.reservation_room_id;
   IF penalty>0 THEN
     INSERT INTO hotel_labs.folio_entries(folio_id,operation_kind,signed_amount,currency,service_date,reason)
     VALUES(account_id,'NO_SHOW',penalty,candidate.currency,p_day,'Штраф за неявку по тарифу');
   END IF;
   processed:=processed+1;
 END LOOP;
 UPDATE hotel_labs.reservations b SET status='NO_SHOW'
 WHERE b.status='CONFIRMED'
   AND EXISTS(SELECT 1 FROM hotel_labs.reservation_rooms child
       JOIN hotel_labs.rooms r USING(room_id)
       WHERE child.reservation_id=b.reservation_id AND r.hotel_id=p_hotel_id)
   AND NOT EXISTS(SELECT 1 FROM hotel_labs.reservation_rooms child
       WHERE child.reservation_id=b.reservation_id AND child.status NOT IN ('NO_SHOW','CANCELLED'));
 RETURN processed;
END $$;


--
-- Name: record_daily_snapshot(bigint, date); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.record_daily_snapshot(p_hotel_id bigint, p_day date) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE rooms_available numeric;
DECLARE occupied numeric;
DECLARE lodging numeric;
BEGIN
 SELECT COUNT(*) INTO rooms_available FROM rooms
 WHERE hotel_id=p_hotel_id AND operational_status NOT IN ('MAINTENANCE','OUT_OF_SERVICE');
 SELECT COUNT(DISTINCT rr.room_id) INTO occupied FROM stays s
 JOIN reservation_rooms rr ON rr.reservation_room_id=s.reservation_room_id
 JOIN rooms r ON r.room_id=rr.room_id
 WHERE r.hotel_id=p_hotel_id AND rr.date_from<=p_day AND rr.date_to>p_day
   AND (s.checked_in_at AT TIME ZONE (SELECT timezone FROM hotels WHERE hotel_id=p_hotel_id))::date<=p_day
   AND (s.checked_out_at IS NULL OR
        (s.checked_out_at AT TIME ZONE (SELECT timezone FROM hotels WHERE hotel_id=p_hotel_id))::date>p_day);
 SELECT COALESCE(SUM(fe.signed_amount),0) INTO lodging
 FROM folio_entries fe JOIN folios f ON f.folio_id=fe.folio_id
 JOIN reservation_rooms rr ON rr.reservation_room_id=f.reservation_room_id
 JOIN rooms r ON r.room_id=rr.room_id
 WHERE r.hotel_id=p_hotel_id AND fe.service_date=p_day AND fe.operation_kind='LODGING';
 UPDATE operational_days SET report_snapshot=jsonb_build_object(
   'available_room_nights',rooms_available,'occupied_room_nights',occupied,
   'lodging_revenue',lodging)
 WHERE hotel_id=p_hotel_id AND business_date=p_day AND status<>'CLOSED';
END $$;


--
-- Name: release_expired_holds(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.release_expired_holds() RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE n integer;
BEGIN
 UPDATE reservation_rooms SET status='CANCELLED'
 WHERE status='HELD' AND hold_expires_at IS NOT NULL
   AND hold_expires_at < now();
 GET DIAGNOSTICS n=ROW_COUNT;
 RETURN n;
END $$;


--
-- Name: release_hotel_holds(bigint, integer); Type: PROCEDURE; Schema: hotel_labs; Owner: -
--

CREATE PROCEDURE hotel_labs.release_hotel_holds(IN p_hotel_id bigint, INOUT p_released_rooms integer DEFAULT 0)
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'hotel_labs'
    AS $$
DECLARE
    v_booking_ids bigint[];
BEGIN
    PERFORM 1 FROM hotels WHERE hotel_id = p_hotel_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Гостиница % не существует', p_hotel_id USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(7007, p_hotel_id::integer);
    WITH released AS (
        UPDATE reservation_rooms rr
        SET status = 'CANCELLED'
        FROM rooms r
        WHERE r.room_id = rr.room_id AND r.hotel_id = p_hotel_id
          AND rr.status = 'HELD' AND rr.hold_expires_at <= statement_timestamp()
        RETURNING rr.reservation_id
    )
    SELECT array_agg(DISTINCT reservation_id), count(*)::integer
    INTO v_booking_ids, p_released_rooms FROM released;

    UPDATE reservations b SET status = 'CANCELLED'
    WHERE b.reservation_id = ANY (v_booking_ids)
      AND b.status = 'DRAFT'
      AND NOT EXISTS (
          SELECT 1 FROM reservation_rooms rr
          WHERE rr.reservation_id = b.reservation_id AND rr.status <> 'CANCELLED'
      );
END;
$$;


--
-- Name: trg_append_only(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 RAISE EXCEPTION 'Журнал % неизменяем: создайте корректирующую операцию',TG_TABLE_NAME;
END $$;


--
-- Name: trg_audit_row(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_audit_row() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE entity_id bigint;
DECLARE h bigint;
DECLARE actor bigint;
DECLARE rowdata jsonb;
BEGIN
 IF TG_OP='DELETE' THEN rowdata:=to_jsonb(OLD);
 ELSE rowdata:=to_jsonb(NEW); END IF;
 entity_id:=(rowdata->>TG_ARGV[0])::bigint;
 actor:=NULLIF(current_setting('hotel_labs.actor_id',true),'')::bigint;
 IF rowdata ? 'hotel_id' THEN
  h:=NULLIF(rowdata->>'hotel_id','')::bigint;
 END IF;
 INSERT INTO audit_events(hotel_id,actor_user_id,entity_type,entity_id,action,details)
 VALUES(h,actor,TG_TABLE_NAME,entity_id,TG_OP,
   jsonb_build_object('primary_key',TG_ARGV[0],
       'source_table',TG_TABLE_NAME,'operation',TG_OP));
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_check_reservation_room(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_check_reservation_room() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
 rhotel bigint;
 rcat bigint;
 rstatus text;
 thotel bigint;
 tcat bigint;
 capacity_limit integer;
 related_contract bigint;
 contract_hotel bigint;
 c_start date;
 c_end date;
 c_status text;
 booking_kind text;
BEGIN
 SELECT hotel_id,category_id,operational_status INTO rhotel,rcat,rstatus
   FROM rooms WHERE room_id=NEW.room_id;
 SELECT hotel_id,category_id INTO thotel,tcat FROM tariffs WHERE tariff_id=NEW.tariff_id;
 IF rhotel IS DISTINCT FROM thotel OR rcat IS DISTINCT FROM tcat THEN
  RAISE EXCEPTION 'Категория или гостиница тарифа не соответствует номеру';
 END IF;
 SELECT capacity INTO capacity_limit FROM room_categories WHERE category_id=rcat;
 IF NEW.guests_count > capacity_limit THEN
  RAISE EXCEPTION 'Вместимость номера превышена: % > %',NEW.guests_count,capacity_limit;
 END IF;
 IF NEW.status IN ('HELD','CONFIRMED') AND rstatus IN ('MAINTENANCE','OUT_OF_SERVICE') THEN
  IF TG_OP='INSERT' THEN
   RAISE EXCEPTION 'Номер % выведен из продажи',NEW.room_id;
  ELSIF NEW.room_id IS DISTINCT FROM OLD.room_id OR
        NEW.date_from IS DISTINCT FROM OLD.date_from OR
        NEW.date_to IS DISTINCT FROM OLD.date_to THEN
   RAISE EXCEPTION 'Номер % выведен из продажи',NEW.room_id;
  END IF;
 END IF;
 SELECT contract_id,booking_type INTO related_contract,booking_kind FROM reservations
  WHERE reservation_id=NEW.reservation_id;
 IF booking_kind='CORPORATE' AND related_contract IS NULL THEN
  RAISE EXCEPTION 'Для корпоративного бронирования обязателен договор';
 END IF;
 IF related_contract IS NOT NULL THEN
  SELECT hotel_id,valid_from,valid_to,status INTO contract_hotel,c_start,c_end,c_status
  FROM corporate_contracts WHERE contract_id=related_contract;
  IF (contract_hotel IS NOT NULL AND contract_hotel<>rhotel)
     OR c_start>NEW.date_from OR c_end<NEW.date_to OR c_status<>'ACTIVE' THEN
   RAISE EXCEPTION 'Корпоративный договор недействителен для этого номера/периода';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_folio_close_guard(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_folio_close_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE b numeric;
BEGIN
 IF OLD.status='CLOSED' AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'Закрытый лицевой счёт запрещено редактировать';
 END IF;
 IF NEW.status='CLOSED' AND OLD.status<>'CLOSED' THEN
  SELECT COALESCE(SUM(signed_amount),0) INTO b FROM folio_entries WHERE folio_id=NEW.folio_id;
  IF abs(b)>0.005 THEN RAISE EXCEPTION 'Нельзя закрыть folio %, баланс %',NEW.folio_id,b; END IF;
  NEW.closed_at=COALESCE(NEW.closed_at,now());
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_folio_entry_guard(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_folio_entry_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
 fstatus text;
 folio_currency varchar(3);
 order_status text;
 order_rr bigint;
 folio_rr bigint;
BEGIN
 SELECT status,currency,reservation_room_id INTO fstatus,folio_currency,folio_rr
 FROM folios WHERE folio_id=NEW.folio_id FOR UPDATE;
 IF fstatus <> 'OPEN' THEN RAISE EXCEPTION 'Счёт уже закрыт'; END IF;
 IF NEW.currency<>folio_currency THEN RAISE EXCEPTION 'Несоответствие валюты folio'; END IF;
 IF NEW.operation_kind='SERVICE' THEN
  IF NEW.service_order_id IS NULL THEN
   RAISE EXCEPTION 'Начисление за услугу должно ссылаться на заказ услуги';
  END IF;
  SELECT status,reservation_room_id INTO order_status,order_rr
    FROM service_orders WHERE service_order_id=NEW.service_order_id;
  IF order_status<>'COMPLETED' OR order_rr<>folio_rr THEN
    RAISE EXCEPTION 'Начислять разрешено только оказанную услугу по этому folio';
  END IF;
 END IF;
 IF NEW.operation_kind='DAMAGE' THEN
  IF NEW.maintenance_id IS NULL THEN
   RAISE EXCEPTION 'Начисление ущерба должно ссылаться на ремонтную заявку';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM maintenance_requests mr
    JOIN reservation_rooms rr ON rr.room_id=mr.room_id
    WHERE rr.reservation_room_id=folio_rr AND mr.maintenance_id=NEW.maintenance_id
      AND mr.damage_assessment <> '{}'::jsonb) THEN
   RAISE EXCEPTION 'Ущерб должен быть подтверждён и относиться к этому номеру';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_housekeeping_done(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_housekeeping_done() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 IF NEW.status='DONE' AND OLD.status<>'DONE' THEN
  IF NOT EXISTS(SELECT 1 FROM maintenance_requests
    WHERE room_id=NEW.room_id AND blocking AND status NOT IN ('DONE','CANCELLED'))
   AND NOT EXISTS(SELECT 1 FROM housekeeping_tasks
    WHERE room_id=NEW.room_id AND housekeeping_id<>NEW.housekeeping_id
      AND status IN ('NEW','IN_PROGRESS'))
   AND NOT EXISTS(SELECT 1 FROM stays s JOIN reservation_rooms rr
    ON rr.reservation_room_id=s.reservation_room_id
    WHERE rr.room_id=NEW.room_id AND s.status='ACTIVE') THEN
   UPDATE rooms SET operational_status='READY'
    WHERE room_id=NEW.room_id AND operational_status='CLEANING';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_loyalty_positive(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_loyalty_positive() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE bal bigint;
BEGIN
 PERFORM 1 FROM users WHERE user_id=NEW.guest_id FOR UPDATE;
 SELECT COALESCE(SUM(points),0) INTO bal FROM loyalty_ledger WHERE guest_id=NEW.guest_id;
 IF bal+NEW.points<0 THEN
  RAISE EXCEPTION 'Недостаточно баллов: есть %, списание %',bal,NEW.points;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_maintenance_asset_check(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_maintenance_asset_check() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE asset_room bigint;
BEGIN
 IF NEW.asset_id IS NOT NULL THEN
  SELECT room_id INTO asset_room FROM room_assets WHERE asset_id=NEW.asset_id;
  IF asset_room IS DISTINCT FROM NEW.room_id THEN
   RAISE EXCEPTION 'Оснащение и ремонт относятся к разным номерам';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_maintenance_lifecycle(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_maintenance_lifecycle() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE rr record;
DECLARE the_hotel bigint;
DECLARE just_blocked boolean;
BEGIN
 IF TG_OP='INSERT' THEN
  just_blocked := NEW.blocking AND NEW.status IN ('OPEN','IN_PROGRESS','WAITING_PARTS');
 ELSE
  just_blocked := NEW.blocking AND NEW.status IN ('OPEN','IN_PROGRESS','WAITING_PARTS')
    AND (OLD.blocking IS DISTINCT FROM NEW.blocking OR OLD.status IS DISTINCT FROM NEW.status);
 END IF;
 IF just_blocked THEN
  UPDATE rooms SET operational_status='MAINTENANCE'
   WHERE room_id=NEW.room_id AND operational_status NOT IN ('MAINTENANCE','OUT_OF_SERVICE');
  SELECT hotel_id INTO the_hotel FROM rooms WHERE room_id=NEW.room_id;
  FOR rr IN SELECT reservation_room_id,reservation_id FROM reservation_rooms
   WHERE room_id=NEW.room_id AND date_to>=current_date
     AND status IN ('HELD','CONFIRMED','OCCUPIED') LOOP
   INSERT INTO integration_messages(hotel_id,provider,direction,message_type,payload)
   VALUES(the_hotel,'INTERNAL','INTERNAL','RELOCATION_REQUIRED',
      jsonb_build_object('maintenance_id',NEW.maintenance_id,
      'reservation_room_id',rr.reservation_room_id,'reservation_id',rr.reservation_id));
  END LOOP;
 ELSIF TG_OP='UPDATE' THEN
  IF NEW.status='DONE' AND OLD.status<>'DONE' AND NEW.blocking THEN
   IF NOT EXISTS(SELECT 1 FROM maintenance_requests mr
       WHERE mr.room_id=NEW.room_id AND mr.maintenance_id<>NEW.maintenance_id
         AND mr.blocking AND mr.status NOT IN ('DONE','CANCELLED')) THEN
    UPDATE rooms SET operational_status='CLEANING'
      WHERE room_id=NEW.room_id AND operational_status='MAINTENANCE';
    INSERT INTO housekeeping_tasks(room_id,task_type,status)
       VALUES (NEW.room_id,'AFTER_REPAIR','NEW');
   END IF;
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_open_folio(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_open_folio() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 INSERT INTO folios(reservation_room_id,currency)
 VALUES(NEW.reservation_room_id,NEW.currency);
 RETURN NEW;
END $$;


--
-- Name: trg_operational_day_close(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_operational_day_close() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE step jsonb;
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.status='CLOSED' THEN
   RAISE EXCEPTION 'Сутки нельзя сразу создавать закрытыми: сначала ночной аудит';
  END IF;
  RETURN NEW;
 END IF;
 IF OLD.status='CLOSED' AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'Закрытый операционный день нельзя изменять напрямую';
 END IF;
 IF NEW.status='CLOSED' AND OLD.status<>'CLOSED' THEN
  IF jsonb_array_length(NEW.audit_steps)=0 THEN
   RAISE EXCEPTION 'Нельзя закрыть сутки без этапов ночного аудита';
  END IF;
  FOR step IN SELECT value FROM jsonb_array_elements(NEW.audit_steps) LOOP
   IF step->>'status' IS DISTINCT FROM 'COMPLETED' THEN
    RAISE EXCEPTION 'Есть незавершённый этап ночного аудита';
   END IF;
  END LOOP;
  IF jsonb_array_length(NEW.discrepancies)>0 THEN
   RAISE EXCEPTION 'Есть неурегулированные расхождения';
  END IF;
  IF NEW.cash_reconciliation->>'status' IS DISTINCT FROM 'MATCHED' THEN
   RAISE EXCEPTION 'Требуется успешная сверка кассы';
  END IF;
  NEW.closed_at=COALESCE(NEW.closed_at,now());
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_payment_consistency(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_payment_consistency() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE e_kind text;
DECLARE e_amount numeric;
DECLARE e_folio bigint;
BEGIN
 IF NEW.status='SUCCEEDED' AND NEW.payment_kind<>'PREAUTHORIZE' THEN
  IF NEW.folio_entry_id IS NULL THEN
   RAISE EXCEPTION 'Успешный платёж должен быть отражён в финансовом регистре';
  END IF;
 END IF;
 IF NEW.folio_entry_id IS NOT NULL THEN
  SELECT operation_kind,signed_amount,folio_id INTO e_kind,e_amount,e_folio
   FROM folio_entries WHERE entry_id=NEW.folio_entry_id;
  IF e_folio<>NEW.folio_id OR abs(e_amount)<>NEW.amount OR
    (NEW.payment_kind='REFUND' AND e_kind<>'REFUND') OR
    (NEW.payment_kind IN ('SALE','CAPTURE') AND e_kind<>'PAYMENT') THEN
   RAISE EXCEPTION 'Платёж не соответствует проводке folio';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_purchase_order_guard(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_purchase_order_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE req_status text;
DECLARE req_hotel bigint;
DECLARE v jsonb;
DECLARE itemhotel bigint;
BEGIN
 SELECT status,hotel_id INTO req_status,req_hotel
 FROM purchase_requests WHERE request_id=NEW.request_id FOR UPDATE;
 IF req_status <> 'APPROVED' THEN
  RAISE EXCEPTION 'Заказ поставщику возможен только по согласованной заявке';
 END IF;
 FOR v IN SELECT value FROM jsonb_array_elements(NEW.order_lines) LOOP
  IF NOT (v ? 'item_id' AND v ? 'quantity' AND v ? 'unit_price') OR
     (v->>'quantity')::numeric<=0 OR (v->>'unit_price')::numeric<0 THEN
    RAISE EXCEPTION 'Каждая позиция заказа: item_id, quantity>0, unit_price>=0';
  END IF;
  SELECT hotel_id INTO itemhotel FROM stock_items WHERE item_id=(v->>'item_id')::bigint;
  IF itemhotel IS DISTINCT FROM req_hotel THEN
   RAISE EXCEPTION 'Позиция заказа принадлежит чужой гостинице';
  END IF;
 END LOOP;
 RETURN NEW;
END $$;


--
-- Name: trg_purchase_request_guard(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_purchase_request_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE v jsonb;
DECLARE itemhotel bigint;
BEGIN
 FOR v IN SELECT value FROM jsonb_array_elements(NEW.lines) LOOP
  IF NOT (v ? 'item_id' AND v ? 'quantity') OR (v->>'quantity')::numeric<=0 THEN
   RAISE EXCEPTION 'Позиция заявки: item_id и положительное quantity';
  END IF;
  SELECT hotel_id INTO itemhotel FROM stock_items WHERE item_id=(v->>'item_id')::bigint;
  IF itemhotel IS DISTINCT FROM NEW.hotel_id THEN
   RAISE EXCEPTION 'Заявка содержит позицию чужой гостиницы';
  END IF;
 END LOOP;
 RETURN NEW;
END $$;


--
-- Name: trg_reservation_guest_limit(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_reservation_guest_limit() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE cap integer;
DECLARE used integer;
BEGIN
 SELECT guests_count INTO cap FROM reservation_rooms
 WHERE reservation_room_id=NEW.reservation_room_id FOR UPDATE;
 SELECT COUNT(*) INTO used FROM reservation_guests
 WHERE reservation_room_id=NEW.reservation_room_id
   AND (TG_OP='INSERT' OR reservation_guest_id<>NEW.reservation_guest_id);
 IF used>=cap THEN RAISE EXCEPTION 'Список гостей превышает вместимость бронирования'; END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_room_ready_guard(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_room_ready_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 IF NEW.operational_status='READY' AND OLD.operational_status<>'READY' THEN
  IF EXISTS (SELECT 1 FROM maintenance_requests
             WHERE room_id=NEW.room_id AND blocking
               AND status NOT IN ('DONE','CANCELLED')) THEN
   RAISE EXCEPTION 'Есть незавершённый блокирующий ремонт';
  END IF;
  IF EXISTS (SELECT 1 FROM housekeeping_tasks
             WHERE room_id=NEW.room_id AND status IN ('NEW','IN_PROGRESS')) THEN
   RAISE EXCEPTION 'Номер ещё требует уборки';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_room_status_history(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_room_status_history() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 IF NEW.operational_status IS DISTINCT FROM OLD.operational_status THEN
  INSERT INTO room_status_history(room_id,changed_by,old_status,new_status,reason)
  VALUES (NEW.room_id,NULLIF(current_setting('hotel_labs.actor_id',true),'')::bigint,
   OLD.operational_status,NEW.operational_status,
   NULLIF(current_setting('hotel_labs.status_reason',true),''));
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_service_completion(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_service_completion() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'hotel_labs', 'public'
    AS $$
DECLARE
    amount numeric(14,2);
BEGIN
    IF NEW.status <> 'COMPLETED' THEN
        RETURN NEW;
    END IF;
    IF TG_WHEN = 'BEFORE' THEN
        NEW.completed_at := coalesce(NEW.completed_at, statement_timestamp());
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.status = 'COMPLETED' THEN
        RETURN NEW;
    END IF;
    amount := round(NEW.quantity * NEW.unit_price, 2);
    IF amount = 0 THEN
        RETURN NEW;
    END IF;
    INSERT INTO folio_entries
        (folio_id, operation_kind, signed_amount, currency, service_date, service_order_id, reason, posted_by)
    SELECT f.folio_id, 'SERVICE', amount, f.currency,
        (NEW.completed_at AT TIME ZONE h.timezone)::date,
        NEW.service_order_id, 'Оказание дополнительной услуги',
        coalesce(nullif(current_setting('hotel_labs.actor_id', true),'')::bigint, NEW.assigned_to)
    FROM folios f
    JOIN reservation_rooms rr USING (reservation_room_id)
    JOIN rooms r USING (room_id)
    JOIN hotels h USING (hotel_id)
    WHERE f.reservation_room_id = NEW.reservation_room_id
      AND NOT EXISTS (
          SELECT 1 FROM folio_entries prior WHERE prior.operation_kind='SERVICE'
            AND prior.service_order_id=NEW.service_order_id
      )
    ON CONFLICT (service_order_id) WHERE operation_kind='SERVICE' AND service_order_id IS NOT NULL
    DO NOTHING;
    IF NOT FOUND AND NOT EXISTS (
        SELECT 1 FROM folio_entries
        WHERE service_order_id=NEW.service_order_id AND operation_kind='SERVICE'
    ) THEN
        RAISE EXCEPTION 'По заказу услуги не найден folio';
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: trg_service_hotel_check(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_service_hotel_check() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE sh bigint;
DECLARE rh bigint;
BEGIN
 SELECT hotel_id INTO sh FROM service_catalog WHERE service_id=NEW.service_id;
 SELECT r.hotel_id INTO rh FROM rooms r JOIN reservation_rooms rr ON rr.room_id=r.room_id
 WHERE rr.reservation_room_id=NEW.reservation_room_id;
 IF sh IS DISTINCT FROM rh THEN RAISE EXCEPTION 'Услуга чужой гостиницы'; END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_stay_after_close(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_stay_after_close() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE the_room bigint;
BEGIN
 IF NEW.status='CLOSED' AND OLD.status<>'CLOSED' THEN
  SELECT room_id INTO the_room FROM reservation_rooms
  WHERE reservation_room_id=NEW.reservation_room_id;
  UPDATE reservation_rooms SET status='COMPLETED'
  WHERE reservation_room_id=NEW.reservation_room_id;
  UPDATE rooms SET operational_status='CLEANING'
  WHERE room_id=the_room AND operational_status='READY';
  INSERT INTO housekeeping_tasks(room_id,task_type,status,priority)
  VALUES(the_room,'CHECKOUT','NEW',2);
  UPDATE reservations SET status='CHECKED_OUT'
  WHERE reservation_id=(SELECT reservation_id FROM reservation_rooms
                        WHERE reservation_room_id=NEW.reservation_room_id)
    AND NOT EXISTS (SELECT 1 FROM reservation_rooms rr
      WHERE rr.reservation_id=reservations.reservation_id
      AND rr.status IN ('HELD','CONFIRMED','OCCUPIED'));
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_stay_after_insert(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_stay_after_insert() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
 UPDATE reservation_rooms SET status='OCCUPIED'
 WHERE reservation_room_id=NEW.reservation_room_id;
 UPDATE reservations SET status='CHECKED_IN'
 WHERE reservation_id=(SELECT reservation_id FROM reservation_rooms
                       WHERE reservation_room_id=NEW.reservation_room_id)
   AND status='CONFIRMED';
 RETURN NEW;
END $$;


--
-- Name: trg_stay_before_insert(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_stay_before_insert() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
 room_status text;
 rr_status text;
 the_room bigint;
BEGIN
 SELECT rr.room_id,rr.status,r.operational_status
  INTO the_room,rr_status,room_status FROM reservation_rooms rr
  JOIN rooms r ON r.room_id=rr.room_id
  WHERE rr.reservation_room_id=NEW.reservation_room_id FOR UPDATE OF rr,r;
 IF rr_status <> 'CONFIRMED' THEN
  RAISE EXCEPTION 'Заезд допускается только по подтверждённому бронированию';
 END IF;
 IF room_status <> 'READY' THEN
  RAISE EXCEPTION 'Номер не готов к заезду (состояние: %)',room_status;
 END IF;
 IF EXISTS (SELECT 1 FROM stays s JOIN reservation_rooms rs
       ON rs.reservation_room_id=s.reservation_room_id
       WHERE rs.room_id=the_room AND s.status='ACTIVE') THEN
  RAISE EXCEPTION 'В номере уже есть активное проживание';
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_stay_close_guard(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_stay_close_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE related_folio_status text;
BEGIN
 IF OLD.status='CLOSED' AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'Закрытое проживание нельзя менять';
 END IF;
 IF NEW.status='CLOSED' AND OLD.status<>'CLOSED' THEN
  SELECT status INTO related_folio_status FROM folios
  WHERE reservation_room_id=NEW.reservation_room_id;
  IF related_folio_status IS DISTINCT FROM 'CLOSED' THEN
   RAISE EXCEPTION 'Перед выездом нужно закрыть folio';
  END IF;
  NEW.checked_out_at=COALESCE(NEW.checked_out_at,now());
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_stock_low_alert(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_stock_low_alert() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE bal numeric;
DECLARE limit_qty numeric;
DECLARE h bigint;
BEGIN
 SELECT quantity,hotel_id,min_qty INTO bal,h,limit_qty
  FROM v_stock_balances WHERE item_id=NEW.item_id;
 IF bal<=limit_qty THEN
  INSERT INTO integration_messages(hotel_id,provider,direction,message_type,payload)
  VALUES(h,'INTERNAL','INTERNAL','STOCK_REPLENISHMENT',
     jsonb_build_object('item_id',NEW.item_id,'quantity',bal,'minimum',limit_qty));
 END IF;
 RETURN NEW;
END $$;


--
-- Name: trg_stock_positive(); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.trg_stock_positive() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE bal numeric;
DECLARE stock_hotel bigint;
DECLARE order_hotel bigint;
BEGIN
 SELECT hotel_id INTO stock_hotel FROM stock_items WHERE item_id=NEW.item_id FOR UPDATE;
 SELECT COALESCE(SUM(signed_qty),0) INTO bal
 FROM stock_movements WHERE item_id=NEW.item_id;
 IF bal + NEW.signed_qty < 0 THEN
  RAISE EXCEPTION 'Отрицательный остаток по товару %: % + %',NEW.item_id,bal,NEW.signed_qty;
 END IF;
 IF NEW.purchase_order_id IS NOT NULL THEN
  SELECT pr.hotel_id INTO order_hotel FROM purchase_orders po
    JOIN purchase_requests pr ON pr.request_id=po.request_id
    WHERE po.order_id=NEW.purchase_order_id;
  IF stock_hotel IS DISTINCT FROM order_hotel THEN
   RAISE EXCEPTION 'Склад и заказ поставщику относятся к разным гостиницам';
  END IF;
 END IF;
 RETURN NEW;
END $$;


--
-- Name: user_has_role(bigint, text, bigint); Type: FUNCTION; Schema: hotel_labs; Owner: -
--

CREATE FUNCTION hotel_labs.user_has_role(p_user_id bigint, p_role text, p_hotel_id bigint) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
 SELECT EXISTS(SELECT 1 FROM role_assignments a
 WHERE a.user_id=p_user_id AND a.role_code=p_role
   AND a.revoked_at IS NULL
   AND (a.hotel_id IS NULL OR a.hotel_id=p_hotel_id));
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: sessions; Type: TABLE; Schema: app_security; Owner: -
--

CREATE TABLE app_security.sessions (
    token_hash text NOT NULL,
    user_id bigint NOT NULL,
    csrf_token text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    last_seen_at timestamp with time zone
);


--
-- Name: audit_events; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.audit_events (
    event_id bigint NOT NULL,
    hotel_id bigint,
    actor_user_id bigint,
    entity_type text NOT NULL,
    entity_id bigint,
    action text NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT audit_events_details_check CHECK ((jsonb_typeof(details) = 'object'::text))
);


--
-- Name: audit_events_event_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.audit_events ALTER COLUMN event_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.audit_events_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: corporate_contracts; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.corporate_contracts (
    contract_id bigint NOT NULL,
    customer_name text NOT NULL,
    customer_inn text,
    representative_id bigint,
    hotel_id bigint,
    valid_from date NOT NULL,
    valid_to date NOT NULL,
    status text DEFAULT 'ACTIVE'::text NOT NULL,
    postpay_allowed boolean DEFAULT false NOT NULL,
    credit_limit numeric(14,2) DEFAULT 0 NOT NULL,
    room_quotas jsonb DEFAULT '[]'::jsonb NOT NULL,
    negotiated_rates jsonb DEFAULT '[]'::jsonb NOT NULL,
    terms jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT corporate_contracts_check CHECK ((valid_to >= valid_from)),
    CONSTRAINT corporate_contracts_credit_limit_check CHECK ((credit_limit >= (0)::numeric)),
    CONSTRAINT corporate_contracts_negotiated_rates_check CHECK ((jsonb_typeof(negotiated_rates) = 'array'::text)),
    CONSTRAINT corporate_contracts_room_quotas_check CHECK ((jsonb_typeof(room_quotas) = 'array'::text)),
    CONSTRAINT corporate_contracts_status_check CHECK ((status = ANY (ARRAY['DRAFT'::text, 'ACTIVE'::text, 'SUSPENDED'::text, 'EXPIRED'::text]))),
    CONSTRAINT corporate_contracts_terms_check CHECK ((jsonb_typeof(terms) = 'object'::text))
);


--
-- Name: corporate_contracts_contract_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.corporate_contracts ALTER COLUMN contract_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.corporate_contracts_contract_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: fiscal_receipts; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.fiscal_receipts (
    receipt_id bigint NOT NULL,
    payment_id bigint NOT NULL,
    receipt_kind text NOT NULL,
    fiscal_number text,
    fiscal_sign text,
    fiscal_storage text,
    status text DEFAULT 'PENDING'::text NOT NULL,
    issued_at timestamp with time zone,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT fiscal_receipts_payload_check CHECK ((jsonb_typeof(payload) = 'object'::text)),
    CONSTRAINT fiscal_receipts_receipt_kind_check CHECK ((receipt_kind = ANY (ARRAY['SALE'::text, 'REFUND'::text, 'CORRECTION'::text]))),
    CONSTRAINT fiscal_receipts_status_check CHECK ((status = ANY (ARRAY['PENDING'::text, 'ISSUED'::text, 'FAILED'::text, 'RETRY'::text])))
);


--
-- Name: fiscal_receipts_receipt_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.fiscal_receipts ALTER COLUMN receipt_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.fiscal_receipts_receipt_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: folio_entries; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.folio_entries (
    entry_id bigint NOT NULL,
    folio_id bigint NOT NULL,
    operation_kind text NOT NULL,
    signed_amount numeric(14,2) NOT NULL,
    currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    service_date date,
    service_order_id bigint,
    source_entry_id bigint,
    reason text,
    posted_by bigint,
    posted_at timestamp with time zone DEFAULT now() NOT NULL,
    maintenance_id bigint,
    CONSTRAINT folio_entries_check CHECK ((((operation_kind = ANY (ARRAY['LODGING'::text, 'SERVICE'::text, 'DAMAGE'::text, 'NO_SHOW'::text, 'OTHER_CHARGE'::text, 'REFUND'::text])) AND (signed_amount > (0)::numeric)) OR ((operation_kind = ANY (ARRAY['PAYMENT'::text, 'DISCOUNT'::text])) AND (signed_amount < (0)::numeric)) OR (operation_kind = 'CORRECTION'::text))),
    CONSTRAINT folio_entries_currency_check CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT folio_entries_operation_kind_check CHECK ((operation_kind = ANY (ARRAY['LODGING'::text, 'SERVICE'::text, 'DAMAGE'::text, 'NO_SHOW'::text, 'OTHER_CHARGE'::text, 'PAYMENT'::text, 'DISCOUNT'::text, 'REFUND'::text, 'CORRECTION'::text]))),
    CONSTRAINT folio_entries_signed_amount_check CHECK ((signed_amount <> (0)::numeric))
);


--
-- Name: folio_entries_entry_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.folio_entries ALTER COLUMN entry_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.folio_entries_entry_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: folios; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.folios (
    folio_id bigint NOT NULL,
    reservation_room_id bigint NOT NULL,
    status text DEFAULT 'OPEN'::text NOT NULL,
    currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    opened_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_at timestamp with time zone,
    CONSTRAINT folios_check CHECK ((((status = 'OPEN'::text) AND (closed_at IS NULL)) OR ((status = 'CLOSED'::text) AND (closed_at IS NOT NULL)))),
    CONSTRAINT folios_currency_check CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT folios_status_check CHECK ((status = ANY (ARRAY['OPEN'::text, 'CLOSED'::text])))
);


--
-- Name: folios_folio_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.folios ALTER COLUMN folio_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.folios_folio_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: hotels; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.hotels (
    hotel_id bigint NOT NULL,
    name text NOT NULL,
    address text NOT NULL,
    timezone text DEFAULT 'Europe/Moscow'::text NOT NULL,
    check_in_time time without time zone DEFAULT '14:00:00'::time without time zone NOT NULL,
    check_out_time time without time zone DEFAULT '12:00:00'::time without time zone NOT NULL,
    active boolean DEFAULT true NOT NULL,
    settings jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT hotels_settings_check CHECK ((jsonb_typeof(settings) = 'object'::text))
);


--
-- Name: hotels_hotel_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.hotels ALTER COLUMN hotel_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.hotels_hotel_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: housekeeping_tasks; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.housekeeping_tasks (
    housekeeping_id bigint NOT NULL,
    room_id bigint NOT NULL,
    assigned_to bigint,
    task_type text NOT NULL,
    priority integer DEFAULT 2 NOT NULL,
    due_at timestamp with time zone,
    status text DEFAULT 'NEW'::text NOT NULL,
    result text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT housekeeping_tasks_check CHECK (((status <> 'DONE'::text) OR ((result IS NOT NULL) AND (completed_at IS NOT NULL) AND (assigned_to IS NOT NULL)))),
    CONSTRAINT housekeeping_tasks_priority_check CHECK (((priority >= 1) AND (priority <= 4))),
    CONSTRAINT housekeeping_tasks_status_check CHECK ((status = ANY (ARRAY['NEW'::text, 'IN_PROGRESS'::text, 'DONE'::text, 'CANCELLED'::text]))),
    CONSTRAINT housekeeping_tasks_task_type_check CHECK ((task_type = ANY (ARRAY['CHECKOUT'::text, 'DAILY'::text, 'DEEP'::text, 'AFTER_REPAIR'::text])))
);


--
-- Name: housekeeping_tasks_housekeeping_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.housekeeping_tasks ALTER COLUMN housekeeping_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.housekeeping_tasks_housekeeping_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: integration_messages; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.integration_messages (
    message_id bigint NOT NULL,
    hotel_id bigint,
    provider text NOT NULL,
    direction text NOT NULL,
    external_id text,
    message_type text NOT NULL,
    status text DEFAULT 'NEW'::text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    response jsonb DEFAULT '{}'::jsonb NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    retry_at timestamp with time zone,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    processed_at timestamp with time zone,
    CONSTRAINT integration_messages_attempts_check CHECK ((attempts >= 0)),
    CONSTRAINT integration_messages_direction_check CHECK ((direction = ANY (ARRAY['IN'::text, 'OUT'::text, 'INTERNAL'::text]))),
    CONSTRAINT integration_messages_payload_check CHECK ((jsonb_typeof(payload) = 'object'::text)),
    CONSTRAINT integration_messages_response_check CHECK ((jsonb_typeof(response) = 'object'::text)),
    CONSTRAINT integration_messages_status_check CHECK ((status = ANY (ARRAY['NEW'::text, 'PROCESSING'::text, 'SUCCEEDED'::text, 'RETRY'::text, 'FAILED'::text])))
);


--
-- Name: integration_messages_message_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.integration_messages ALTER COLUMN message_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.integration_messages_message_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: loyalty_ledger; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.loyalty_ledger (
    loyalty_entry_id bigint NOT NULL,
    guest_id bigint NOT NULL,
    hotel_id bigint,
    reservation_id bigint,
    entry_kind text NOT NULL,
    points integer NOT NULL,
    reason text NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT loyalty_ledger_check CHECK ((((entry_kind = ANY (ARRAY['EARN'::text, 'REFUND'::text])) AND (points > 0)) OR ((entry_kind = 'SPEND'::text) AND (points < 0)) OR (entry_kind = 'ADJUSTMENT'::text))),
    CONSTRAINT loyalty_ledger_entry_kind_check CHECK ((entry_kind = ANY (ARRAY['EARN'::text, 'SPEND'::text, 'REFUND'::text, 'ADJUSTMENT'::text]))),
    CONSTRAINT loyalty_ledger_points_check CHECK ((points <> 0))
);


--
-- Name: loyalty_ledger_loyalty_entry_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.loyalty_ledger ALTER COLUMN loyalty_entry_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.loyalty_ledger_loyalty_entry_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: maintenance_requests; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.maintenance_requests (
    maintenance_id bigint NOT NULL,
    room_id bigint NOT NULL,
    asset_id bigint,
    reported_by bigint,
    assigned_to bigint,
    description text NOT NULL,
    priority text DEFAULT 'NORMAL'::text NOT NULL,
    blocking boolean DEFAULT false NOT NULL,
    status text DEFAULT 'OPEN'::text NOT NULL,
    due_at timestamp with time zone,
    work_log jsonb DEFAULT '[]'::jsonb NOT NULL,
    parts_used jsonb DEFAULT '[]'::jsonb NOT NULL,
    damage_assessment jsonb DEFAULT '{}'::jsonb NOT NULL,
    responsible_guest_id bigint,
    labor_cost numeric(14,2) DEFAULT 0 NOT NULL,
    materials_cost numeric(14,2) DEFAULT 0 NOT NULL,
    additional_cost numeric(14,2) DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT maintenance_requests_additional_cost_check CHECK ((additional_cost >= (0)::numeric)),
    CONSTRAINT maintenance_requests_check CHECK (((status <> 'DONE'::text) OR (completed_at IS NOT NULL))),
    CONSTRAINT maintenance_requests_damage_assessment_check CHECK ((jsonb_typeof(damage_assessment) = 'object'::text)),
    CONSTRAINT maintenance_requests_labor_cost_check CHECK ((labor_cost >= (0)::numeric)),
    CONSTRAINT maintenance_requests_materials_cost_check CHECK ((materials_cost >= (0)::numeric)),
    CONSTRAINT maintenance_requests_parts_used_check CHECK ((jsonb_typeof(parts_used) = 'array'::text)),
    CONSTRAINT maintenance_requests_priority_check CHECK ((priority = ANY (ARRAY['LOW'::text, 'NORMAL'::text, 'HIGH'::text, 'CRITICAL'::text]))),
    CONSTRAINT maintenance_requests_status_check CHECK ((status = ANY (ARRAY['OPEN'::text, 'IN_PROGRESS'::text, 'WAITING_PARTS'::text, 'DONE'::text, 'CANCELLED'::text]))),
    CONSTRAINT maintenance_requests_work_log_check CHECK ((jsonb_typeof(work_log) = 'array'::text))
);


--
-- Name: maintenance_requests_maintenance_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.maintenance_requests ALTER COLUMN maintenance_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.maintenance_requests_maintenance_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: operational_days; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.operational_days (
    day_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    business_date date NOT NULL,
    status text DEFAULT 'OPEN'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_at timestamp with time zone,
    audit_steps jsonb DEFAULT '[]'::jsonb NOT NULL,
    cash_reconciliation jsonb DEFAULT '{}'::jsonb NOT NULL,
    discrepancies jsonb DEFAULT '[]'::jsonb NOT NULL,
    report_snapshot jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT operational_days_audit_steps_check CHECK ((jsonb_typeof(audit_steps) = 'array'::text)),
    CONSTRAINT operational_days_cash_reconciliation_check CHECK ((jsonb_typeof(cash_reconciliation) = 'object'::text)),
    CONSTRAINT operational_days_check CHECK (((status <> 'CLOSED'::text) OR (closed_at IS NOT NULL))),
    CONSTRAINT operational_days_discrepancies_check CHECK ((jsonb_typeof(discrepancies) = 'array'::text)),
    CONSTRAINT operational_days_report_snapshot_check CHECK ((jsonb_typeof(report_snapshot) = 'object'::text)),
    CONSTRAINT operational_days_status_check CHECK ((status = ANY (ARRAY['OPEN'::text, 'AUDITING'::text, 'FAILED'::text, 'CLOSED'::text])))
);


--
-- Name: operational_days_day_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.operational_days ALTER COLUMN day_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.operational_days_day_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: payment_transactions; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.payment_transactions (
    payment_id bigint NOT NULL,
    folio_id bigint NOT NULL,
    folio_entry_id bigint,
    payment_kind text NOT NULL,
    provider text NOT NULL,
    provider_transaction_id text,
    payment_method text NOT NULL,
    amount numeric(14,2) NOT NULL,
    currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    status text DEFAULT 'PENDING'::text NOT NULL,
    provider_token text,
    external_payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT payment_transactions_amount_check CHECK ((amount > (0)::numeric)),
    CONSTRAINT payment_transactions_check CHECK (((payment_kind <> 'PREAUTHORIZE'::text) OR (folio_entry_id IS NULL))),
    CONSTRAINT payment_transactions_currency_check CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT payment_transactions_external_payload_check CHECK ((jsonb_typeof(external_payload) = 'object'::text)),
    CONSTRAINT payment_transactions_payment_kind_check CHECK ((payment_kind = ANY (ARRAY['PREAUTHORIZE'::text, 'CAPTURE'::text, 'SALE'::text, 'REFUND'::text]))),
    CONSTRAINT payment_transactions_payment_method_check CHECK ((payment_method = ANY (ARRAY['CARD'::text, 'CASH'::text, 'BANK_TRANSFER'::text, 'OTHER'::text]))),
    CONSTRAINT payment_transactions_status_check CHECK ((status = ANY (ARRAY['PENDING'::text, 'SUCCEEDED'::text, 'FAILED'::text, 'CANCELLED'::text])))
);


--
-- Name: payment_transactions_payment_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.payment_transactions ALTER COLUMN payment_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.payment_transactions_payment_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: purchase_orders; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.purchase_orders (
    order_id bigint NOT NULL,
    request_id bigint NOT NULL,
    supplier_id bigint NOT NULL,
    ordered_by bigint,
    status text DEFAULT 'DRAFT'::text NOT NULL,
    order_lines jsonb NOT NULL,
    deliveries jsonb DEFAULT '[]'::jsonb NOT NULL,
    claims jsonb DEFAULT '[]'::jsonb NOT NULL,
    total_amount numeric(14,2) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ordered_at timestamp with time zone,
    CONSTRAINT purchase_orders_claims_check CHECK ((jsonb_typeof(claims) = 'array'::text)),
    CONSTRAINT purchase_orders_deliveries_check CHECK ((jsonb_typeof(deliveries) = 'array'::text)),
    CONSTRAINT purchase_orders_order_lines_check CHECK (((jsonb_typeof(order_lines) = 'array'::text) AND (jsonb_array_length(order_lines) > 0))),
    CONSTRAINT purchase_orders_status_check CHECK ((status = ANY (ARRAY['DRAFT'::text, 'ORDERED'::text, 'PARTIAL'::text, 'RECEIVED'::text, 'CLAIM'::text, 'CLOSED'::text, 'CANCELLED'::text]))),
    CONSTRAINT purchase_orders_total_amount_check CHECK ((total_amount >= (0)::numeric))
);


--
-- Name: purchase_orders_order_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.purchase_orders ALTER COLUMN order_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.purchase_orders_order_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: purchase_requests; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.purchase_requests (
    request_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    maintenance_id bigint,
    requested_by bigint NOT NULL,
    approved_by bigint,
    status text DEFAULT 'DRAFT'::text NOT NULL,
    lines jsonb NOT NULL,
    approvals jsonb DEFAULT '[]'::jsonb NOT NULL,
    estimated_total numeric(14,2) DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    approved_at timestamp with time zone,
    CONSTRAINT purchase_requests_approvals_check CHECK ((jsonb_typeof(approvals) = 'array'::text)),
    CONSTRAINT purchase_requests_check CHECK (((status <> 'APPROVED'::text) OR ((approved_by IS NOT NULL) AND (approved_at IS NOT NULL)))),
    CONSTRAINT purchase_requests_estimated_total_check CHECK ((estimated_total >= (0)::numeric)),
    CONSTRAINT purchase_requests_lines_check CHECK (((jsonb_typeof(lines) = 'array'::text) AND (jsonb_array_length(lines) > 0))),
    CONSTRAINT purchase_requests_status_check CHECK ((status = ANY (ARRAY['DRAFT'::text, 'SUBMITTED'::text, 'IN_APPROVAL'::text, 'APPROVED'::text, 'REJECTED'::text, 'CANCELLED'::text])))
);


--
-- Name: purchase_requests_request_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.purchase_requests ALTER COLUMN request_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.purchase_requests_request_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: reservation_guests; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.reservation_guests (
    reservation_guest_id bigint NOT NULL,
    reservation_room_id bigint NOT NULL,
    guest_id bigint,
    full_name text NOT NULL,
    birth_date date,
    document_kind text,
    document_number text,
    citizenship text,
    migration_status text DEFAULT 'NOT_SENT'::text NOT NULL,
    migration_payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT reservation_guests_migration_payload_check CHECK ((jsonb_typeof(migration_payload) = 'object'::text)),
    CONSTRAINT reservation_guests_migration_status_check CHECK ((migration_status = ANY (ARRAY['NOT_SENT'::text, 'QUEUED'::text, 'SENT'::text, 'ACCEPTED'::text, 'FAILED'::text])))
);


--
-- Name: reservation_guests_reservation_guest_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.reservation_guests ALTER COLUMN reservation_guest_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.reservation_guests_reservation_guest_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: reservation_rooms; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.reservation_rooms (
    reservation_room_id bigint NOT NULL,
    reservation_id bigint NOT NULL,
    room_id bigint NOT NULL,
    tariff_id bigint NOT NULL,
    date_from date NOT NULL,
    date_to date NOT NULL,
    guests_count integer DEFAULT 1 NOT NULL,
    price_total numeric(14,2) DEFAULT 0 NOT NULL,
    currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    nightly_prices jsonb DEFAULT '[]'::jsonb NOT NULL,
    status text DEFAULT 'HELD'::text NOT NULL,
    hold_expires_at timestamp with time zone,
    CONSTRAINT reservation_rooms_check CHECK ((date_to > date_from)),
    CONSTRAINT reservation_rooms_currency_check CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT reservation_rooms_guests_count_check CHECK ((guests_count > 0)),
    CONSTRAINT reservation_rooms_nightly_prices_check CHECK ((jsonb_typeof(nightly_prices) = 'array'::text)),
    CONSTRAINT reservation_rooms_price_total_check CHECK ((price_total >= (0)::numeric)),
    CONSTRAINT reservation_rooms_status_check CHECK ((status = ANY (ARRAY['HELD'::text, 'CONFIRMED'::text, 'OCCUPIED'::text, 'COMPLETED'::text, 'CANCELLED'::text, 'NO_SHOW'::text])))
);


--
-- Name: reservation_rooms_reservation_room_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.reservation_rooms ALTER COLUMN reservation_room_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.reservation_rooms_reservation_room_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: reservations; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.reservations (
    reservation_id bigint NOT NULL,
    guest_id bigint NOT NULL,
    contract_id bigint,
    booking_type text DEFAULT 'INDIVIDUAL'::text NOT NULL,
    source text DEFAULT 'DIRECT'::text NOT NULL,
    external_reference text,
    status text DEFAULT 'DRAFT'::text NOT NULL,
    group_reference text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    cancelled_at timestamp with time zone,
    cancellation_reason text,
    notes jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT reservations_booking_type_check CHECK ((booking_type = ANY (ARRAY['INDIVIDUAL'::text, 'GROUP'::text, 'CORPORATE'::text]))),
    CONSTRAINT reservations_check CHECK (((booking_type <> 'CORPORATE'::text) OR (contract_id IS NOT NULL))),
    CONSTRAINT reservations_notes_check CHECK ((jsonb_typeof(notes) = 'object'::text)),
    CONSTRAINT reservations_source_check CHECK ((source = ANY (ARRAY['DIRECT'::text, 'OTA'::text, 'AGENT'::text, 'WALKIN'::text]))),
    CONSTRAINT reservations_status_check CHECK ((status = ANY (ARRAY['DRAFT'::text, 'CONFIRMED'::text, 'CHECKED_IN'::text, 'CHECKED_OUT'::text, 'CANCELLED'::text, 'NO_SHOW'::text])))
);


--
-- Name: reservations_reservation_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.reservations ALTER COLUMN reservation_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.reservations_reservation_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: role_assignments; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.role_assignments (
    assignment_id bigint NOT NULL,
    user_id bigint NOT NULL,
    hotel_id bigint,
    role_code text NOT NULL,
    permissions jsonb DEFAULT '[]'::jsonb NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT role_assignments_check CHECK (((revoked_at IS NULL) OR (revoked_at >= granted_at))),
    CONSTRAINT role_assignments_permissions_check CHECK ((jsonb_typeof(permissions) = 'array'::text)),
    CONSTRAINT role_assignments_role_code_check CHECK ((role_code = ANY (ARRAY['GUEST'::text, 'RECEPTIONIST'::text, 'HOTEL_MANAGER'::text, 'NETWORK_MANAGER'::text, 'HOUSEKEEPER'::text, 'ENGINEER'::text, 'BUYER'::text, 'STOCK_CLERK'::text, 'ACCOUNTANT'::text, 'SYSTEM_ADMIN'::text, 'AGENT'::text])))
);


--
-- Name: role_assignments_assignment_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.role_assignments ALTER COLUMN assignment_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.role_assignments_assignment_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: room_assets; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.room_assets (
    asset_id bigint NOT NULL,
    room_id bigint NOT NULL,
    name text NOT NULL,
    inventory_number text,
    acquisition_cost numeric(14,2),
    condition text DEFAULT 'WORKING'::text NOT NULL,
    installed_at date,
    retired_at date,
    asset_details jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT room_assets_acquisition_cost_check CHECK ((acquisition_cost >= (0)::numeric)),
    CONSTRAINT room_assets_asset_details_check CHECK ((jsonb_typeof(asset_details) = 'object'::text)),
    CONSTRAINT room_assets_check CHECK (((retired_at IS NULL) OR (installed_at IS NULL) OR (retired_at >= installed_at))),
    CONSTRAINT room_assets_condition_check CHECK ((condition = ANY (ARRAY['WORKING'::text, 'NEEDS_REPAIR'::text, 'UNDER_REPAIR'::text, 'RETIRED'::text])))
);


--
-- Name: room_assets_asset_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.room_assets ALTER COLUMN asset_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.room_assets_asset_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: room_categories; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.room_categories (
    category_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    name text NOT NULL,
    capacity integer NOT NULL,
    description text,
    amenities jsonb DEFAULT '[]'::jsonb NOT NULL,
    photos jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT room_categories_amenities_check CHECK ((jsonb_typeof(amenities) = 'array'::text)),
    CONSTRAINT room_categories_capacity_check CHECK ((capacity > 0)),
    CONSTRAINT room_categories_photos_check CHECK ((jsonb_typeof(photos) = 'array'::text))
);


--
-- Name: room_categories_category_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.room_categories ALTER COLUMN category_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.room_categories_category_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: room_status_history; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.room_status_history (
    history_id bigint NOT NULL,
    room_id bigint NOT NULL,
    changed_by bigint,
    old_status text,
    new_status text NOT NULL,
    reason text,
    changed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: room_status_history_history_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.room_status_history ALTER COLUMN history_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.room_status_history_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rooms; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.rooms (
    room_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    category_id bigint NOT NULL,
    room_number text NOT NULL,
    operational_status text DEFAULT 'READY'::text NOT NULL,
    note text,
    CONSTRAINT rooms_operational_status_check CHECK ((operational_status = ANY (ARRAY['READY'::text, 'CLEANING'::text, 'MAINTENANCE'::text, 'OUT_OF_SERVICE'::text])))
);


--
-- Name: rooms_room_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.rooms ALTER COLUMN room_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.rooms_room_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_catalog; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.service_catalog (
    service_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    name text NOT NULL,
    department text NOT NULL,
    price numeric(14,2) NOT NULL,
    currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    charging_rule jsonb DEFAULT '{}'::jsonb NOT NULL,
    active boolean DEFAULT true NOT NULL,
    CONSTRAINT service_catalog_charging_rule_check CHECK ((jsonb_typeof(charging_rule) = 'object'::text)),
    CONSTRAINT service_catalog_currency_check CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT service_catalog_price_check CHECK ((price >= (0)::numeric))
);


--
-- Name: service_catalog_service_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.service_catalog ALTER COLUMN service_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.service_catalog_service_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: service_orders; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.service_orders (
    service_order_id bigint NOT NULL,
    reservation_room_id bigint NOT NULL,
    service_id bigint NOT NULL,
    ordered_by bigint,
    assigned_to bigint,
    quantity numeric(12,2) DEFAULT 1 NOT NULL,
    unit_price numeric(14,2) NOT NULL,
    status text DEFAULT 'REQUESTED'::text NOT NULL,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT service_orders_check CHECK (((status <> 'COMPLETED'::text) OR (completed_at IS NOT NULL))),
    CONSTRAINT service_orders_details_check CHECK ((jsonb_typeof(details) = 'object'::text)),
    CONSTRAINT service_orders_quantity_check CHECK ((quantity > (0)::numeric)),
    CONSTRAINT service_orders_status_check CHECK ((status = ANY (ARRAY['REQUESTED'::text, 'IN_PROGRESS'::text, 'COMPLETED'::text, 'CANCELLED'::text]))),
    CONSTRAINT service_orders_unit_price_check CHECK ((unit_price >= (0)::numeric))
);


--
-- Name: service_orders_service_order_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.service_orders ALTER COLUMN service_order_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.service_orders_service_order_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: stays; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.stays (
    stay_id bigint NOT NULL,
    reservation_room_id bigint NOT NULL,
    checked_in_at timestamp with time zone DEFAULT now() NOT NULL,
    checked_out_at timestamp with time zone,
    status text DEFAULT 'ACTIVE'::text NOT NULL,
    assigned_by bigint,
    checkin_details jsonb DEFAULT '{}'::jsonb NOT NULL,
    checkout_details jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT stays_check CHECK ((((status = 'ACTIVE'::text) AND (checked_out_at IS NULL)) OR ((status = 'CLOSED'::text) AND (checked_out_at IS NOT NULL)))),
    CONSTRAINT stays_check1 CHECK (((checked_out_at IS NULL) OR (checked_out_at >= checked_in_at))),
    CONSTRAINT stays_checkin_details_check CHECK ((jsonb_typeof(checkin_details) = 'object'::text)),
    CONSTRAINT stays_checkout_details_check CHECK ((jsonb_typeof(checkout_details) = 'object'::text)),
    CONSTRAINT stays_status_check CHECK ((status = ANY (ARRAY['ACTIVE'::text, 'CLOSED'::text])))
);


--
-- Name: stays_stay_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.stays ALTER COLUMN stay_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.stays_stay_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: stock_items; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.stock_items (
    item_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    sku text,
    name text NOT NULL,
    unit text NOT NULL,
    min_qty numeric(14,3) DEFAULT 0 NOT NULL,
    cost_per_unit numeric(14,2) DEFAULT 0 NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    CONSTRAINT stock_items_cost_per_unit_check CHECK ((cost_per_unit >= (0)::numeric)),
    CONSTRAINT stock_items_min_qty_check CHECK ((min_qty >= (0)::numeric))
);


--
-- Name: stock_items_item_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.stock_items ALTER COLUMN item_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.stock_items_item_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: stock_movements; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.stock_movements (
    movement_id bigint NOT NULL,
    item_id bigint NOT NULL,
    movement_kind text NOT NULL,
    signed_qty numeric(14,3) NOT NULL,
    unit_cost numeric(14,2),
    purchase_order_id bigint,
    maintenance_id bigint,
    housekeeping_id bigint,
    performed_by bigint,
    external_key text,
    notes text,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT stock_movements_check CHECK ((((movement_kind = 'RECEIPT'::text) AND (signed_qty > (0)::numeric)) OR ((movement_kind = 'ISSUE'::text) AND (signed_qty < (0)::numeric)) OR (movement_kind = 'ADJUSTMENT'::text))),
    CONSTRAINT stock_movements_movement_kind_check CHECK ((movement_kind = ANY (ARRAY['RECEIPT'::text, 'ISSUE'::text, 'ADJUSTMENT'::text]))),
    CONSTRAINT stock_movements_signed_qty_check CHECK ((signed_qty <> (0)::numeric)),
    CONSTRAINT stock_movements_unit_cost_check CHECK ((unit_cost >= (0)::numeric))
);


--
-- Name: stock_movements_movement_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.stock_movements ALTER COLUMN movement_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.stock_movements_movement_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: suppliers; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.suppliers (
    supplier_id bigint NOT NULL,
    name text NOT NULL,
    inn text,
    contacts jsonb DEFAULT '{}'::jsonb NOT NULL,
    contract_info jsonb DEFAULT '{}'::jsonb NOT NULL,
    active boolean DEFAULT true NOT NULL,
    CONSTRAINT suppliers_contacts_check CHECK ((jsonb_typeof(contacts) = 'object'::text)),
    CONSTRAINT suppliers_contract_info_check CHECK ((jsonb_typeof(contract_info) = 'object'::text))
);


--
-- Name: suppliers_supplier_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.suppliers ALTER COLUMN supplier_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.suppliers_supplier_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tariff_versions; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.tariff_versions (
    version_id bigint NOT NULL,
    tariff_id bigint NOT NULL,
    valid_from date NOT NULL,
    valid_to date NOT NULL,
    nightly_price numeric(14,2) NOT NULL,
    changed_by bigint,
    pricing_policy jsonb DEFAULT '{}'::jsonb NOT NULL,
    change_reason text DEFAULT 'Плановое изменение'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    superseded_at timestamp with time zone,
    CONSTRAINT tariff_versions_check CHECK ((valid_to > valid_from)),
    CONSTRAINT tariff_versions_nightly_price_check CHECK ((nightly_price >= (0)::numeric)),
    CONSTRAINT tariff_versions_pricing_policy_check CHECK ((jsonb_typeof(pricing_policy) = 'object'::text))
);


--
-- Name: tariff_versions_version_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.tariff_versions ALTER COLUMN version_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.tariff_versions_version_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: tariffs; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.tariffs (
    tariff_id bigint NOT NULL,
    hotel_id bigint NOT NULL,
    category_id bigint NOT NULL,
    name text NOT NULL,
    base_price numeric(14,2) NOT NULL,
    currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    refundable boolean DEFAULT true NOT NULL,
    prepay_percent numeric(5,2) DEFAULT 0 NOT NULL,
    no_show_percent numeric(5,2) DEFAULT 0 NOT NULL,
    sales_rules jsonb DEFAULT '{}'::jsonb NOT NULL,
    active boolean DEFAULT true NOT NULL,
    CONSTRAINT tariffs_base_price_check CHECK ((base_price >= (0)::numeric)),
    CONSTRAINT tariffs_currency_check CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT tariffs_no_show_percent_check CHECK (((no_show_percent >= (0)::numeric) AND (no_show_percent <= (100)::numeric))),
    CONSTRAINT tariffs_prepay_percent_check CHECK (((prepay_percent >= (0)::numeric) AND (prepay_percent <= (100)::numeric))),
    CONSTRAINT tariffs_sales_rules_check CHECK ((jsonb_typeof(sales_rules) = 'object'::text))
);


--
-- Name: tariffs_tariff_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.tariffs ALTER COLUMN tariff_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.tariffs_tariff_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: users; Type: TABLE; Schema: hotel_labs; Owner: -
--

CREATE TABLE hotel_labs.users (
    user_id bigint NOT NULL,
    full_name text NOT NULL,
    email text,
    phone text,
    user_kind text DEFAULT 'GUEST'::text NOT NULL,
    password_hash text,
    locale text DEFAULT 'ru'::text NOT NULL,
    preferred_currency character varying(3) DEFAULT 'RUB'::character varying NOT NULL,
    active boolean DEFAULT true NOT NULL,
    profile jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT users_check CHECK (((email IS NOT NULL) OR (phone IS NOT NULL))),
    CONSTRAINT users_preferred_currency_check CHECK (((preferred_currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT users_profile_check CHECK ((jsonb_typeof(profile) = 'object'::text)),
    CONSTRAINT users_user_kind_check CHECK ((user_kind = ANY (ARRAY['GUEST'::text, 'STAFF'::text, 'CORPORATE'::text])))
);


--
-- Name: users_user_id_seq; Type: SEQUENCE; Schema: hotel_labs; Owner: -
--

ALTER TABLE hotel_labs.users ALTER COLUMN user_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME hotel_labs.users_user_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: v_daily_kpis; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_daily_kpis AS
 SELECT hotel_id,
    business_date,
    ((report_snapshot ->> 'available_room_nights'::text))::numeric AS available_room_nights,
    ((report_snapshot ->> 'occupied_room_nights'::text))::numeric AS occupied_room_nights,
    ((report_snapshot ->> 'lodging_revenue'::text))::numeric AS lodging_revenue,
    round((((100)::numeric * ((report_snapshot ->> 'occupied_room_nights'::text))::numeric) / NULLIF(((report_snapshot ->> 'available_room_nights'::text))::numeric, (0)::numeric)), 2) AS occupancy_percent,
    round((((report_snapshot ->> 'lodging_revenue'::text))::numeric / NULLIF(((report_snapshot ->> 'occupied_room_nights'::text))::numeric, (0)::numeric)), 2) AS adr,
    round((((report_snapshot ->> 'lodging_revenue'::text))::numeric / NULLIF(((report_snapshot ->> 'available_room_nights'::text))::numeric, (0)::numeric)), 2) AS revpar
   FROM hotel_labs.operational_days d
  WHERE (status = 'CLOSED'::text);


--
-- Name: v_folio_balances; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_folio_balances AS
SELECT
    NULL::bigint AS folio_id,
    NULL::bigint AS reservation_room_id,
    NULL::text AS status,
    NULL::character varying(3) AS currency,
    NULL::numeric(14,2) AS balance;


--
-- Name: v_integration_health; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_integration_health AS
 SELECT provider,
    hotel_id,
    direction,
    max(processed_at) FILTER (WHERE (status = 'SUCCEEDED'::text)) AS last_success,
    count(*) FILTER (WHERE (status = ANY (ARRAY['NEW'::text, 'PROCESSING'::text, 'RETRY'::text]))) AS pending_count,
    count(*) FILTER (WHERE (status = 'FAILED'::text)) AS failed_count
   FROM hotel_labs.integration_messages
  GROUP BY provider, hotel_id, direction;


--
-- Name: v_loyalty_balances; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_loyalty_balances AS
 SELECT u.user_id,
    COALESCE(sum(l.points), (0)::bigint) AS points_balance
   FROM (hotel_labs.users u
     LEFT JOIN hotel_labs.loyalty_ledger l ON ((l.guest_id = u.user_id)))
  GROUP BY u.user_id;


--
-- Name: v_network_daily_kpis; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_network_daily_kpis AS
 SELECT business_date,
    sum(available_room_nights) AS available_room_nights,
    sum(occupied_room_nights) AS occupied_room_nights,
    sum(lodging_revenue) AS lodging_revenue,
    round((((100)::numeric * sum(occupied_room_nights)) / NULLIF(sum(available_room_nights), (0)::numeric)), 2) AS occupancy_percent,
    round((sum(lodging_revenue) / NULLIF(sum(occupied_room_nights), (0)::numeric)), 2) AS adr,
    round((sum(lodging_revenue) / NULLIF(sum(available_room_nights), (0)::numeric)), 2) AS revpar
   FROM hotel_labs.v_daily_kpis
  GROUP BY business_date;


--
-- Name: v_room_availability; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_room_availability AS
 SELECT room_id,
    hotel_id,
    room_number,
    category_id,
    operational_status,
    (NOT (EXISTS ( SELECT 1
           FROM (hotel_labs.stays s
             JOIN hotel_labs.reservation_rooms rr ON ((rr.reservation_room_id = s.reservation_room_id)))
          WHERE ((rr.room_id = r.room_id) AND (s.status = 'ACTIVE'::text))))) AS not_currently_occupied
   FROM hotel_labs.rooms r;


--
-- Name: v_stock_balances; Type: VIEW; Schema: hotel_labs; Owner: -
--

CREATE VIEW hotel_labs.v_stock_balances AS
SELECT
    NULL::bigint AS item_id,
    NULL::bigint AS hotel_id,
    NULL::text AS name,
    NULL::text AS unit,
    NULL::numeric(14,3) AS min_qty,
    NULL::numeric(14,3) AS quantity,
    NULL::boolean AS requires_replenishment;


--
-- Name: sessions sessions_pkey; Type: CONSTRAINT; Schema: app_security; Owner: -
--

ALTER TABLE ONLY app_security.sessions
    ADD CONSTRAINT sessions_pkey PRIMARY KEY (token_hash);


--
-- Name: audit_events audit_events_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.audit_events
    ADD CONSTRAINT audit_events_pkey PRIMARY KEY (event_id);


--
-- Name: corporate_contracts corporate_contracts_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.corporate_contracts
    ADD CONSTRAINT corporate_contracts_pkey PRIMARY KEY (contract_id);


--
-- Name: fiscal_receipts fiscal_receipts_payment_id_receipt_kind_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.fiscal_receipts
    ADD CONSTRAINT fiscal_receipts_payment_id_receipt_kind_key UNIQUE (payment_id, receipt_kind);


--
-- Name: fiscal_receipts fiscal_receipts_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.fiscal_receipts
    ADD CONSTRAINT fiscal_receipts_pkey PRIMARY KEY (receipt_id);


--
-- Name: folio_entries folio_entries_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folio_entries
    ADD CONSTRAINT folio_entries_pkey PRIMARY KEY (entry_id);


--
-- Name: folios folios_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folios
    ADD CONSTRAINT folios_pkey PRIMARY KEY (folio_id);


--
-- Name: folios folios_reservation_room_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folios
    ADD CONSTRAINT folios_reservation_room_id_key UNIQUE (reservation_room_id);


--
-- Name: hotels hotels_name_address_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.hotels
    ADD CONSTRAINT hotels_name_address_key UNIQUE (name, address);


--
-- Name: hotels hotels_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.hotels
    ADD CONSTRAINT hotels_pkey PRIMARY KEY (hotel_id);


--
-- Name: housekeeping_tasks housekeeping_tasks_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.housekeeping_tasks
    ADD CONSTRAINT housekeeping_tasks_pkey PRIMARY KEY (housekeeping_id);


--
-- Name: integration_messages integration_messages_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.integration_messages
    ADD CONSTRAINT integration_messages_pkey PRIMARY KEY (message_id);


--
-- Name: loyalty_ledger loyalty_ledger_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.loyalty_ledger
    ADD CONSTRAINT loyalty_ledger_pkey PRIMARY KEY (loyalty_entry_id);


--
-- Name: maintenance_requests maintenance_requests_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.maintenance_requests
    ADD CONSTRAINT maintenance_requests_pkey PRIMARY KEY (maintenance_id);


--
-- Name: reservation_rooms no_two_reservations_one_room; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_rooms
    ADD CONSTRAINT no_two_reservations_one_room EXCLUDE USING gist (room_id WITH =, daterange(date_from, date_to, '[)'::text) WITH &&) WHERE ((status = ANY (ARRAY['HELD'::text, 'CONFIRMED'::text, 'OCCUPIED'::text])));


--
-- Name: operational_days operational_days_hotel_id_business_date_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.operational_days
    ADD CONSTRAINT operational_days_hotel_id_business_date_key UNIQUE (hotel_id, business_date);


--
-- Name: operational_days operational_days_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.operational_days
    ADD CONSTRAINT operational_days_pkey PRIMARY KEY (day_id);


--
-- Name: payment_transactions payment_transactions_folio_entry_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.payment_transactions
    ADD CONSTRAINT payment_transactions_folio_entry_id_key UNIQUE (folio_entry_id);


--
-- Name: payment_transactions payment_transactions_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.payment_transactions
    ADD CONSTRAINT payment_transactions_pkey PRIMARY KEY (payment_id);


--
-- Name: payment_transactions payment_transactions_provider_provider_transaction_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.payment_transactions
    ADD CONSTRAINT payment_transactions_provider_provider_transaction_id_key UNIQUE (provider, provider_transaction_id);


--
-- Name: purchase_orders purchase_orders_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_orders
    ADD CONSTRAINT purchase_orders_pkey PRIMARY KEY (order_id);


--
-- Name: purchase_requests purchase_requests_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_requests
    ADD CONSTRAINT purchase_requests_pkey PRIMARY KEY (request_id);


--
-- Name: reservation_guests reservation_guests_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_guests
    ADD CONSTRAINT reservation_guests_pkey PRIMARY KEY (reservation_guest_id);


--
-- Name: reservation_guests reservation_guests_reservation_room_id_guest_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_guests
    ADD CONSTRAINT reservation_guests_reservation_room_id_guest_id_key UNIQUE (reservation_room_id, guest_id);


--
-- Name: reservation_rooms reservation_rooms_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_rooms
    ADD CONSTRAINT reservation_rooms_pkey PRIMARY KEY (reservation_room_id);


--
-- Name: reservations reservations_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservations
    ADD CONSTRAINT reservations_pkey PRIMARY KEY (reservation_id);


--
-- Name: role_assignments role_assignments_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.role_assignments
    ADD CONSTRAINT role_assignments_pkey PRIMARY KEY (assignment_id);


--
-- Name: room_assets room_assets_inventory_number_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_assets
    ADD CONSTRAINT room_assets_inventory_number_key UNIQUE (inventory_number);


--
-- Name: room_assets room_assets_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_assets
    ADD CONSTRAINT room_assets_pkey PRIMARY KEY (asset_id);


--
-- Name: room_categories room_categories_category_id_hotel_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_categories
    ADD CONSTRAINT room_categories_category_id_hotel_id_key UNIQUE (category_id, hotel_id);


--
-- Name: room_categories room_categories_hotel_id_name_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_categories
    ADD CONSTRAINT room_categories_hotel_id_name_key UNIQUE (hotel_id, name);


--
-- Name: room_categories room_categories_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_categories
    ADD CONSTRAINT room_categories_pkey PRIMARY KEY (category_id);


--
-- Name: room_status_history room_status_history_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_status_history
    ADD CONSTRAINT room_status_history_pkey PRIMARY KEY (history_id);


--
-- Name: rooms rooms_hotel_id_room_number_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.rooms
    ADD CONSTRAINT rooms_hotel_id_room_number_key UNIQUE (hotel_id, room_number);


--
-- Name: rooms rooms_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.rooms
    ADD CONSTRAINT rooms_pkey PRIMARY KEY (room_id);


--
-- Name: rooms rooms_room_id_hotel_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.rooms
    ADD CONSTRAINT rooms_room_id_hotel_id_key UNIQUE (room_id, hotel_id);


--
-- Name: service_catalog service_catalog_hotel_id_name_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_catalog
    ADD CONSTRAINT service_catalog_hotel_id_name_key UNIQUE (hotel_id, name);


--
-- Name: service_catalog service_catalog_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_catalog
    ADD CONSTRAINT service_catalog_pkey PRIMARY KEY (service_id);


--
-- Name: service_orders service_orders_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_orders
    ADD CONSTRAINT service_orders_pkey PRIMARY KEY (service_order_id);


--
-- Name: stays stays_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stays
    ADD CONSTRAINT stays_pkey PRIMARY KEY (stay_id);


--
-- Name: stays stays_reservation_room_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stays
    ADD CONSTRAINT stays_reservation_room_id_key UNIQUE (reservation_room_id);


--
-- Name: stock_items stock_items_hotel_id_name_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_items
    ADD CONSTRAINT stock_items_hotel_id_name_key UNIQUE (hotel_id, name);


--
-- Name: stock_items stock_items_item_id_hotel_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_items
    ADD CONSTRAINT stock_items_item_id_hotel_id_key UNIQUE (item_id, hotel_id);


--
-- Name: stock_items stock_items_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_items
    ADD CONSTRAINT stock_items_pkey PRIMARY KEY (item_id);


--
-- Name: stock_movements stock_movements_external_key_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT stock_movements_external_key_key UNIQUE (external_key);


--
-- Name: stock_movements stock_movements_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT stock_movements_pkey PRIMARY KEY (movement_id);


--
-- Name: suppliers suppliers_inn_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.suppliers
    ADD CONSTRAINT suppliers_inn_key UNIQUE (inn);


--
-- Name: suppliers suppliers_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.suppliers
    ADD CONSTRAINT suppliers_pkey PRIMARY KEY (supplier_id);


--
-- Name: tariff_versions tariff_version_no_overlap; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariff_versions
    ADD CONSTRAINT tariff_version_no_overlap EXCLUDE USING gist (tariff_id WITH =, daterange(valid_from, valid_to, '[)'::text) WITH &&) WHERE ((superseded_at IS NULL));


--
-- Name: tariff_versions tariff_versions_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariff_versions
    ADD CONSTRAINT tariff_versions_pkey PRIMARY KEY (version_id);


--
-- Name: tariffs tariffs_hotel_id_category_id_name_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariffs
    ADD CONSTRAINT tariffs_hotel_id_category_id_name_key UNIQUE (hotel_id, category_id, name);


--
-- Name: tariffs tariffs_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariffs
    ADD CONSTRAINT tariffs_pkey PRIMARY KEY (tariff_id);


--
-- Name: tariffs tariffs_tariff_id_hotel_id_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariffs
    ADD CONSTRAINT tariffs_tariff_id_hotel_id_key UNIQUE (tariff_id, hotel_id);


--
-- Name: users users_email_key; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.users
    ADD CONSTRAINT users_email_key UNIQUE (email);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (user_id);


--
-- Name: ix_audit_auth_key; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_audit_auth_key ON hotel_labs.audit_events USING btree (((details ->> 'key'::text)), occurred_at DESC) WHERE (entity_type = 'authentication'::text);


--
-- Name: ix_audit_lookup; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_audit_lookup ON hotel_labs.audit_events USING btree (entity_type, entity_id, occurred_at DESC);


--
-- Name: ix_fiscal_status; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_fiscal_status ON hotel_labs.fiscal_receipts USING btree (status, issued_at);


--
-- Name: ix_folio_entries; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_folio_entries ON hotel_labs.folio_entries USING btree (folio_id, posted_at);


--
-- Name: ix_folio_entries_date; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_folio_entries_date ON hotel_labs.folio_entries USING btree (service_date, operation_kind);


--
-- Name: ix_housekeeping; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_housekeeping ON hotel_labs.housekeeping_tasks USING btree (room_id, status, due_at);


--
-- Name: ix_integration_retry; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_integration_retry ON hotel_labs.integration_messages USING btree (status, retry_at);


--
-- Name: ix_loyalty_user; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_loyalty_user ON hotel_labs.loyalty_ledger USING btree (guest_id, occurred_at);


--
-- Name: ix_maintenance; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_maintenance ON hotel_labs.maintenance_requests USING btree (room_id, status, due_at);


--
-- Name: ix_occupants_room; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_occupants_room ON hotel_labs.reservation_guests USING btree (reservation_room_id);


--
-- Name: ix_payment_folio; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_payment_folio ON hotel_labs.payment_transactions USING btree (folio_id, occurred_at);


--
-- Name: ix_purchase_request; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_purchase_request ON hotel_labs.purchase_requests USING btree (hotel_id, status);


--
-- Name: ix_reservation_guest; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_reservation_guest ON hotel_labs.reservations USING btree (guest_id, created_at DESC);


--
-- Name: ix_reservation_period; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_reservation_period ON hotel_labs.reservation_rooms USING btree (room_id, date_from, date_to);


--
-- Name: ix_rooms_category; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_rooms_category ON hotel_labs.rooms USING btree (category_id);


--
-- Name: ix_service_orders; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_service_orders ON hotel_labs.service_orders USING btree (reservation_room_id, status);


--
-- Name: ix_stays_status; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_stays_status ON hotel_labs.stays USING btree (status, checked_in_at);


--
-- Name: ix_stock; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_stock ON hotel_labs.stock_movements USING btree (item_id, occurred_at);


--
-- Name: ix_tariff_version_dates; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE INDEX ix_tariff_version_dates ON hotel_labs.tariff_versions USING btree (tariff_id, valid_from, valid_to);


--
-- Name: ux_charge_once_per_service; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE UNIQUE INDEX ux_charge_once_per_service ON hotel_labs.folio_entries USING btree (service_order_id) WHERE ((operation_kind = 'SERVICE'::text) AND (service_order_id IS NOT NULL));


--
-- Name: ux_integration_inbox_idempotent; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE UNIQUE INDEX ux_integration_inbox_idempotent ON hotel_labs.integration_messages USING btree (provider, direction, external_id) WHERE (external_id IS NOT NULL);


--
-- Name: ux_one_unclosed_day; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE UNIQUE INDEX ux_one_unclosed_day ON hotel_labs.operational_days USING btree (hotel_id) WHERE (status = ANY (ARRAY['OPEN'::text, 'AUDITING'::text, 'FAILED'::text]));


--
-- Name: ux_reservation_external; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE UNIQUE INDEX ux_reservation_external ON hotel_labs.reservations USING btree (source, external_reference) WHERE (external_reference IS NOT NULL);


--
-- Name: ux_role_global_active; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE UNIQUE INDEX ux_role_global_active ON hotel_labs.role_assignments USING btree (user_id, role_code) WHERE ((hotel_id IS NULL) AND (revoked_at IS NULL));


--
-- Name: ux_role_hotel_active; Type: INDEX; Schema: hotel_labs; Owner: -
--

CREATE UNIQUE INDEX ux_role_hotel_active ON hotel_labs.role_assignments USING btree (user_id, hotel_id, role_code) WHERE ((hotel_id IS NOT NULL) AND (revoked_at IS NULL));


--
-- Name: v_folio_balances _RETURN; Type: RULE; Schema: hotel_labs; Owner: -
--

CREATE OR REPLACE VIEW hotel_labs.v_folio_balances AS
 SELECT f.folio_id,
    f.reservation_room_id,
    f.status,
    f.currency,
    (COALESCE(sum(e.signed_amount), (0)::numeric))::numeric(14,2) AS balance
   FROM (hotel_labs.folios f
     LEFT JOIN hotel_labs.folio_entries e ON ((e.folio_id = f.folio_id)))
  GROUP BY f.folio_id;


--
-- Name: v_stock_balances _RETURN; Type: RULE; Schema: hotel_labs; Owner: -
--

CREATE OR REPLACE VIEW hotel_labs.v_stock_balances AS
 SELECT i.item_id,
    i.hotel_id,
    i.name,
    i.unit,
    i.min_qty,
    (COALESCE(sum(m.signed_qty), (0)::numeric))::numeric(14,3) AS quantity,
    (COALESCE(sum(m.signed_qty), (0)::numeric) <= i.min_qty) AS requires_replenishment
   FROM (hotel_labs.stock_items i
     LEFT JOIN hotel_labs.stock_movements m ON ((m.item_id = i.item_id)))
  GROUP BY i.item_id;


--
-- Name: folio_entries audit_folio; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_folio AFTER INSERT OR UPDATE ON hotel_labs.folio_entries FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('entry_id');


--
-- Name: maintenance_requests audit_maintenance; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_maintenance AFTER INSERT OR UPDATE ON hotel_labs.maintenance_requests FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('maintenance_id');


--
-- Name: payment_transactions audit_payments; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_payments AFTER INSERT OR UPDATE ON hotel_labs.payment_transactions FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('payment_id');


--
-- Name: purchase_orders audit_purchase_orders; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_purchase_orders AFTER INSERT OR UPDATE ON hotel_labs.purchase_orders FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('order_id');


--
-- Name: purchase_requests audit_purchase_requests; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_purchase_requests AFTER INSERT OR UPDATE ON hotel_labs.purchase_requests FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('request_id');


--
-- Name: reservations audit_reservations; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_reservations AFTER INSERT OR DELETE OR UPDATE ON hotel_labs.reservations FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('reservation_id');


--
-- Name: role_assignments audit_roles; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_roles AFTER INSERT OR DELETE OR UPDATE ON hotel_labs.role_assignments FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('assignment_id');


--
-- Name: stock_movements audit_stock; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_stock AFTER INSERT ON hotel_labs.stock_movements FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('movement_id');


--
-- Name: tariff_versions audit_tariff_versions; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_tariff_versions AFTER INSERT OR DELETE OR UPDATE ON hotel_labs.tariff_versions FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('version_id');


--
-- Name: tariffs audit_tariffs; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_tariffs AFTER INSERT OR DELETE OR UPDATE ON hotel_labs.tariffs FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('tariff_id');


--
-- Name: users audit_users; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER audit_users AFTER UPDATE ON hotel_labs.users FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_audit_row('user_id');


--
-- Name: reservation_rooms check_reservation_room; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER check_reservation_room BEFORE INSERT OR UPDATE ON hotel_labs.reservation_rooms FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_check_reservation_room();


--
-- Name: rooms check_room_ready; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER check_room_ready BEFORE UPDATE OF operational_status ON hotel_labs.rooms FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_room_ready_guard();


--
-- Name: folios folio_close_guard; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER folio_close_guard BEFORE UPDATE ON hotel_labs.folios FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_folio_close_guard();


--
-- Name: folio_entries folio_entry_guard; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER folio_entry_guard BEFORE INSERT ON hotel_labs.folio_entries FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_folio_entry_guard();


--
-- Name: housekeeping_tasks housekeeping_done; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER housekeeping_done AFTER UPDATE OF status ON hotel_labs.housekeeping_tasks FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_housekeeping_done();


--
-- Name: folio_entries immutable_folio; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER immutable_folio BEFORE DELETE OR UPDATE ON hotel_labs.folio_entries FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_append_only();


--
-- Name: loyalty_ledger immutable_loyalty; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER immutable_loyalty BEFORE DELETE OR UPDATE ON hotel_labs.loyalty_ledger FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_append_only();


--
-- Name: stock_movements immutable_stock; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER immutable_stock BEFORE DELETE OR UPDATE ON hotel_labs.stock_movements FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_append_only();


--
-- Name: rooms log_room_status; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER log_room_status AFTER UPDATE OF operational_status ON hotel_labs.rooms FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_room_status_history();


--
-- Name: loyalty_ledger loyalty_positive; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER loyalty_positive BEFORE INSERT ON hotel_labs.loyalty_ledger FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_loyalty_positive();


--
-- Name: maintenance_requests maintenance_asset_check; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER maintenance_asset_check BEFORE INSERT OR UPDATE OF asset_id, room_id ON hotel_labs.maintenance_requests FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_maintenance_asset_check();


--
-- Name: maintenance_requests maintenance_lifecycle; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER maintenance_lifecycle AFTER INSERT OR UPDATE OF status, blocking ON hotel_labs.maintenance_requests FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_maintenance_lifecycle();


--
-- Name: reservation_rooms open_folio; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER open_folio AFTER INSERT ON hotel_labs.reservation_rooms FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_open_folio();


--
-- Name: operational_days operational_close; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER operational_close BEFORE INSERT OR UPDATE ON hotel_labs.operational_days FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_operational_day_close();


--
-- Name: payment_transactions payment_consistency; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER payment_consistency BEFORE INSERT OR UPDATE ON hotel_labs.payment_transactions FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_payment_consistency();


--
-- Name: purchase_orders purchase_order_guard; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER purchase_order_guard BEFORE INSERT OR UPDATE OF request_id, order_lines ON hotel_labs.purchase_orders FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_purchase_order_guard();


--
-- Name: purchase_requests purchase_request_guard; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER purchase_request_guard BEFORE INSERT OR UPDATE OF lines, hotel_id ON hotel_labs.purchase_requests FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_purchase_request_guard();


--
-- Name: reservation_guests reservation_guest_limit; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER reservation_guest_limit BEFORE INSERT OR UPDATE OF reservation_room_id ON hotel_labs.reservation_guests FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_reservation_guest_limit();


--
-- Name: service_orders service_completion_charge; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER service_completion_charge AFTER INSERT OR UPDATE OF status ON hotel_labs.service_orders FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_service_completion();


--
-- Name: service_orders service_completion_timestamp; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER service_completion_timestamp BEFORE INSERT OR UPDATE OF status ON hotel_labs.service_orders FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_service_completion();


--
-- Name: service_orders service_hotel_check; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER service_hotel_check BEFORE INSERT OR UPDATE OF service_id, reservation_room_id ON hotel_labs.service_orders FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_service_hotel_check();


--
-- Name: stays stay_after_close; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER stay_after_close AFTER UPDATE OF status ON hotel_labs.stays FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_stay_after_close();


--
-- Name: stays stay_close_guard; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER stay_close_guard BEFORE UPDATE ON hotel_labs.stays FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_stay_close_guard();


--
-- Name: stays stay_guard; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER stay_guard BEFORE INSERT ON hotel_labs.stays FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_stay_before_insert();


--
-- Name: stays stay_occupied; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER stay_occupied AFTER INSERT ON hotel_labs.stays FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_stay_after_insert();


--
-- Name: stock_movements stock_low_alert; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER stock_low_alert AFTER INSERT ON hotel_labs.stock_movements FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_stock_low_alert();


--
-- Name: stock_movements stock_positive; Type: TRIGGER; Schema: hotel_labs; Owner: -
--

CREATE TRIGGER stock_positive BEFORE INSERT ON hotel_labs.stock_movements FOR EACH ROW EXECUTE FUNCTION hotel_labs.trg_stock_positive();


--
-- Name: sessions sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: app_security; Owner: -
--

ALTER TABLE ONLY app_security.sessions
    ADD CONSTRAINT sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: audit_events audit_events_actor_user_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.audit_events
    ADD CONSTRAINT audit_events_actor_user_id_fkey FOREIGN KEY (actor_user_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: audit_events audit_events_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.audit_events
    ADD CONSTRAINT audit_events_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: corporate_contracts corporate_contracts_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.corporate_contracts
    ADD CONSTRAINT corporate_contracts_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: corporate_contracts corporate_contracts_representative_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.corporate_contracts
    ADD CONSTRAINT corporate_contracts_representative_id_fkey FOREIGN KEY (representative_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: fiscal_receipts fiscal_receipts_payment_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.fiscal_receipts
    ADD CONSTRAINT fiscal_receipts_payment_id_fkey FOREIGN KEY (payment_id) REFERENCES hotel_labs.payment_transactions(payment_id);


--
-- Name: folio_entries fk_folio_service_order; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folio_entries
    ADD CONSTRAINT fk_folio_service_order FOREIGN KEY (service_order_id) REFERENCES hotel_labs.service_orders(service_order_id);


--
-- Name: maintenance_requests fk_maintenance_asset; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.maintenance_requests
    ADD CONSTRAINT fk_maintenance_asset FOREIGN KEY (asset_id) REFERENCES hotel_labs.room_assets(asset_id);


--
-- Name: stock_movements fk_stock_purchase_order; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT fk_stock_purchase_order FOREIGN KEY (purchase_order_id) REFERENCES hotel_labs.purchase_orders(order_id);


--
-- Name: folio_entries folio_entries_folio_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folio_entries
    ADD CONSTRAINT folio_entries_folio_id_fkey FOREIGN KEY (folio_id) REFERENCES hotel_labs.folios(folio_id);


--
-- Name: folio_entries folio_entries_maintenance_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folio_entries
    ADD CONSTRAINT folio_entries_maintenance_id_fkey FOREIGN KEY (maintenance_id) REFERENCES hotel_labs.maintenance_requests(maintenance_id);


--
-- Name: folio_entries folio_entries_posted_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folio_entries
    ADD CONSTRAINT folio_entries_posted_by_fkey FOREIGN KEY (posted_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: folio_entries folio_entries_source_entry_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folio_entries
    ADD CONSTRAINT folio_entries_source_entry_id_fkey FOREIGN KEY (source_entry_id) REFERENCES hotel_labs.folio_entries(entry_id);


--
-- Name: folios folios_reservation_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.folios
    ADD CONSTRAINT folios_reservation_room_id_fkey FOREIGN KEY (reservation_room_id) REFERENCES hotel_labs.reservation_rooms(reservation_room_id);


--
-- Name: housekeeping_tasks housekeeping_tasks_assigned_to_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.housekeeping_tasks
    ADD CONSTRAINT housekeeping_tasks_assigned_to_fkey FOREIGN KEY (assigned_to) REFERENCES hotel_labs.users(user_id);


--
-- Name: housekeeping_tasks housekeeping_tasks_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.housekeeping_tasks
    ADD CONSTRAINT housekeeping_tasks_room_id_fkey FOREIGN KEY (room_id) REFERENCES hotel_labs.rooms(room_id);


--
-- Name: integration_messages integration_messages_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.integration_messages
    ADD CONSTRAINT integration_messages_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: loyalty_ledger loyalty_ledger_guest_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.loyalty_ledger
    ADD CONSTRAINT loyalty_ledger_guest_id_fkey FOREIGN KEY (guest_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: loyalty_ledger loyalty_ledger_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.loyalty_ledger
    ADD CONSTRAINT loyalty_ledger_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: loyalty_ledger loyalty_ledger_reservation_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.loyalty_ledger
    ADD CONSTRAINT loyalty_ledger_reservation_id_fkey FOREIGN KEY (reservation_id) REFERENCES hotel_labs.reservations(reservation_id);


--
-- Name: maintenance_requests maintenance_requests_assigned_to_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.maintenance_requests
    ADD CONSTRAINT maintenance_requests_assigned_to_fkey FOREIGN KEY (assigned_to) REFERENCES hotel_labs.users(user_id);


--
-- Name: maintenance_requests maintenance_requests_reported_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.maintenance_requests
    ADD CONSTRAINT maintenance_requests_reported_by_fkey FOREIGN KEY (reported_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: maintenance_requests maintenance_requests_responsible_guest_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.maintenance_requests
    ADD CONSTRAINT maintenance_requests_responsible_guest_id_fkey FOREIGN KEY (responsible_guest_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: maintenance_requests maintenance_requests_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.maintenance_requests
    ADD CONSTRAINT maintenance_requests_room_id_fkey FOREIGN KEY (room_id) REFERENCES hotel_labs.rooms(room_id);


--
-- Name: operational_days operational_days_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.operational_days
    ADD CONSTRAINT operational_days_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: payment_transactions payment_transactions_folio_entry_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.payment_transactions
    ADD CONSTRAINT payment_transactions_folio_entry_id_fkey FOREIGN KEY (folio_entry_id) REFERENCES hotel_labs.folio_entries(entry_id);


--
-- Name: payment_transactions payment_transactions_folio_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.payment_transactions
    ADD CONSTRAINT payment_transactions_folio_id_fkey FOREIGN KEY (folio_id) REFERENCES hotel_labs.folios(folio_id);


--
-- Name: purchase_orders purchase_orders_ordered_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_orders
    ADD CONSTRAINT purchase_orders_ordered_by_fkey FOREIGN KEY (ordered_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: purchase_orders purchase_orders_request_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_orders
    ADD CONSTRAINT purchase_orders_request_id_fkey FOREIGN KEY (request_id) REFERENCES hotel_labs.purchase_requests(request_id);


--
-- Name: purchase_orders purchase_orders_supplier_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_orders
    ADD CONSTRAINT purchase_orders_supplier_id_fkey FOREIGN KEY (supplier_id) REFERENCES hotel_labs.suppliers(supplier_id);


--
-- Name: purchase_requests purchase_requests_approved_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_requests
    ADD CONSTRAINT purchase_requests_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: purchase_requests purchase_requests_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_requests
    ADD CONSTRAINT purchase_requests_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: purchase_requests purchase_requests_maintenance_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_requests
    ADD CONSTRAINT purchase_requests_maintenance_id_fkey FOREIGN KEY (maintenance_id) REFERENCES hotel_labs.maintenance_requests(maintenance_id);


--
-- Name: purchase_requests purchase_requests_requested_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.purchase_requests
    ADD CONSTRAINT purchase_requests_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: reservation_guests reservation_guests_guest_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_guests
    ADD CONSTRAINT reservation_guests_guest_id_fkey FOREIGN KEY (guest_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: reservation_guests reservation_guests_reservation_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_guests
    ADD CONSTRAINT reservation_guests_reservation_room_id_fkey FOREIGN KEY (reservation_room_id) REFERENCES hotel_labs.reservation_rooms(reservation_room_id);


--
-- Name: reservation_rooms reservation_rooms_reservation_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_rooms
    ADD CONSTRAINT reservation_rooms_reservation_id_fkey FOREIGN KEY (reservation_id) REFERENCES hotel_labs.reservations(reservation_id);


--
-- Name: reservation_rooms reservation_rooms_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_rooms
    ADD CONSTRAINT reservation_rooms_room_id_fkey FOREIGN KEY (room_id) REFERENCES hotel_labs.rooms(room_id);


--
-- Name: reservation_rooms reservation_rooms_tariff_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservation_rooms
    ADD CONSTRAINT reservation_rooms_tariff_id_fkey FOREIGN KEY (tariff_id) REFERENCES hotel_labs.tariffs(tariff_id);


--
-- Name: reservations reservations_contract_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservations
    ADD CONSTRAINT reservations_contract_id_fkey FOREIGN KEY (contract_id) REFERENCES hotel_labs.corporate_contracts(contract_id);


--
-- Name: reservations reservations_guest_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.reservations
    ADD CONSTRAINT reservations_guest_id_fkey FOREIGN KEY (guest_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: role_assignments role_assignments_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.role_assignments
    ADD CONSTRAINT role_assignments_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: role_assignments role_assignments_user_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.role_assignments
    ADD CONSTRAINT role_assignments_user_id_fkey FOREIGN KEY (user_id) REFERENCES hotel_labs.users(user_id);


--
-- Name: room_assets room_assets_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_assets
    ADD CONSTRAINT room_assets_room_id_fkey FOREIGN KEY (room_id) REFERENCES hotel_labs.rooms(room_id);


--
-- Name: room_categories room_categories_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_categories
    ADD CONSTRAINT room_categories_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: room_status_history room_status_history_changed_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_status_history
    ADD CONSTRAINT room_status_history_changed_by_fkey FOREIGN KEY (changed_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: room_status_history room_status_history_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.room_status_history
    ADD CONSTRAINT room_status_history_room_id_fkey FOREIGN KEY (room_id) REFERENCES hotel_labs.rooms(room_id);


--
-- Name: rooms rooms_category_id_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.rooms
    ADD CONSTRAINT rooms_category_id_hotel_id_fkey FOREIGN KEY (category_id, hotel_id) REFERENCES hotel_labs.room_categories(category_id, hotel_id);


--
-- Name: rooms rooms_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.rooms
    ADD CONSTRAINT rooms_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: service_catalog service_catalog_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_catalog
    ADD CONSTRAINT service_catalog_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: service_orders service_orders_assigned_to_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_orders
    ADD CONSTRAINT service_orders_assigned_to_fkey FOREIGN KEY (assigned_to) REFERENCES hotel_labs.users(user_id);


--
-- Name: service_orders service_orders_ordered_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_orders
    ADD CONSTRAINT service_orders_ordered_by_fkey FOREIGN KEY (ordered_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: service_orders service_orders_reservation_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_orders
    ADD CONSTRAINT service_orders_reservation_room_id_fkey FOREIGN KEY (reservation_room_id) REFERENCES hotel_labs.reservation_rooms(reservation_room_id);


--
-- Name: service_orders service_orders_service_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.service_orders
    ADD CONSTRAINT service_orders_service_id_fkey FOREIGN KEY (service_id) REFERENCES hotel_labs.service_catalog(service_id);


--
-- Name: stays stays_assigned_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stays
    ADD CONSTRAINT stays_assigned_by_fkey FOREIGN KEY (assigned_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: stays stays_reservation_room_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stays
    ADD CONSTRAINT stays_reservation_room_id_fkey FOREIGN KEY (reservation_room_id) REFERENCES hotel_labs.reservation_rooms(reservation_room_id);


--
-- Name: stock_items stock_items_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_items
    ADD CONSTRAINT stock_items_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- Name: stock_movements stock_movements_housekeeping_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT stock_movements_housekeeping_id_fkey FOREIGN KEY (housekeeping_id) REFERENCES hotel_labs.housekeeping_tasks(housekeeping_id);


--
-- Name: stock_movements stock_movements_item_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT stock_movements_item_id_fkey FOREIGN KEY (item_id) REFERENCES hotel_labs.stock_items(item_id);


--
-- Name: stock_movements stock_movements_maintenance_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT stock_movements_maintenance_id_fkey FOREIGN KEY (maintenance_id) REFERENCES hotel_labs.maintenance_requests(maintenance_id);


--
-- Name: stock_movements stock_movements_performed_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.stock_movements
    ADD CONSTRAINT stock_movements_performed_by_fkey FOREIGN KEY (performed_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: tariff_versions tariff_versions_changed_by_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariff_versions
    ADD CONSTRAINT tariff_versions_changed_by_fkey FOREIGN KEY (changed_by) REFERENCES hotel_labs.users(user_id);


--
-- Name: tariff_versions tariff_versions_tariff_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariff_versions
    ADD CONSTRAINT tariff_versions_tariff_id_fkey FOREIGN KEY (tariff_id) REFERENCES hotel_labs.tariffs(tariff_id);


--
-- Name: tariffs tariffs_category_id_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariffs
    ADD CONSTRAINT tariffs_category_id_hotel_id_fkey FOREIGN KEY (category_id, hotel_id) REFERENCES hotel_labs.room_categories(category_id, hotel_id);


--
-- Name: tariffs tariffs_hotel_id_fkey; Type: FK CONSTRAINT; Schema: hotel_labs; Owner: -
--

ALTER TABLE ONLY hotel_labs.tariffs
    ADD CONSTRAINT tariffs_hotel_id_fkey FOREIGN KEY (hotel_id) REFERENCES hotel_labs.hotels(hotel_id);


--
-- PostgreSQL database dump complete
--

REVOKE EXECUTE ON PROCEDURE hotel_labs.open_operational_day(bigint, date, bigint) FROM PUBLIC;
REVOKE EXECUTE ON PROCEDURE hotel_labs.release_hotel_holds(bigint, integer) FROM PUBLIC;

\unrestrict rnsYPKGI1TzWgB3lEib0m7NSeJgulTUZE0aTxJrxC2go9vTbhIbbcqzQQ9LIH80

