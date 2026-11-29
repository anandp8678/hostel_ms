from datetime import date, datetime
import calendar
from decimal import Decimal
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (
    CAPACITY_TO_ROOM_TYPE,
    PAYMENT_METHOD_CHOICES,
    ROOM_TYPE_CAPACITY,
    Building,
    DepositDeduction,
    Fee,
    FeeConfig,
    GatePass,
    Parent,
    Room,
    RoomAllocation,
    RoomChangeRequest,
    SecurityDeposit,
    Student,
    User,
    VisitorLog,
)


def _split(name):
    parts = (name or "").strip().split(" ", 1)
    return parts[0], parts[1] if len(parts) > 1 else ""


def _normalize_key(k):
    if not k:
        return ""
    clean = re.sub(r"[^a-zA-Z0-9]", "", str(k)).lower()
    if clean in ("rollno", "rollnumber", "roll", "studentid", "regno", "registrationno", "studentrollno", "username"):
        return "roll_no"
    if clean in ("room", "roomno", "roomnumber", "allocatedroom", "roomallocated", "assignedroom", "roomassigned"):
        return "room"
    if clean in ("number", "no", "roomnum", "roomdigit", "roomid"):
        return "number"
    if clean in ("capacity", "cap", "beds", "bedcount"):
        return "capacity"
    if clean in ("block", "hostelblock", "blockno"):
        return "block"
    if clean in ("building", "buildingcode", "buildingname", "hostelbuilding", "wing"):
        return "building"
    if clean in ("year", "yearofstudy", "academicyear", "studyyear", "yr"):
        return "year_of_study"
    if clean in ("startdate", "fromdate", "from", "start", "date", "allocateddate", "allocationdate"):
        return "start_date"
    if clean in ("name", "studentname", "student"):
        return "name"
    if clean in ("course", "branch", "department", "dept", "programme", "program"):
        return "course"
    if clean in ("phone", "mobile", "contact", "studentphone", "phonenumber", "mobilephone", "cell"):
        return "phone"
    if clean in ("parentname", "fathername", "guardianname", "parent", "father", "mother"):
        return "parent_name"
    if clean in ("parentphone", "parentmobile", "parentcontact", "fatherphone", "guardianphone", "parentcell"):
        return "parent_phone"
    if clean in ("roomtype", "sharing", "sharingtype", "roomsharing", "type"):
        return "room_type"
    if clean in ("preferredroomtype", "roompreference", "preferredsharing", "prefroomtype", "preference"):
        return "preferred_room_type"
    return clean


def parse_room_type(val, default=""):
    """Parse room sharing strings such as '1', '1 Sharing', 'single', '2_sharing', '3' into canonical keys."""
    if val is None or str(val).strip() == "":
        return default
    s = re.sub(r"[^a-z0-9]", "", str(val).strip().lower())
    if s in ("1", "1sharing", "1bed", "1beds", "single", "one", "onesharing"):
        return "1_sharing"
    if s in ("2", "2sharing", "2bed", "2beds", "double", "two", "twosharing", "dual"):
        return "2_sharing"
    if s in ("3", "3sharing", "3bed", "3beds", "triple", "three", "threesharing", "triplesharing"):
        return "3_sharing"
    return default


def parse_year(val, default=1):
    """Parse academic year strings such as '1', '1st Year', '2', 'Second Year' into 1..4."""
    if val is None or str(val).strip() == "":
        return default
    s = str(val).strip().lower()
    if s in ("1", "1st", "first", "1st year", "first year", "i"):
        return 1
    if s in ("2", "2nd", "second", "2nd year", "second year", "ii"):
        return 2
    if s in ("3", "3rd", "third", "3rd year", "third year", "iii"):
        return 3
    if s in ("4", "4th", "fourth", "4th year", "fourth year", "iv"):
        return 4
    digits = re.search(r"[1-4]", s)
    if digits:
        return int(digits.group())
    raise ValueError(f"Invalid academic year '{val}'. Must be 1, 2, 3, or 4.")


def find_building(val=""):
    """Resolve a Building instance from a Building object, pk, code, or name."""
    if not val:
        return None
    if isinstance(val, Building):
        return val
    s = str(val).strip()
    if not s:
        return None
    if s.isdigit():
        b = Building.objects.filter(pk=int(s)).first()
        if b:
            return b
    b = Building.objects.filter(code__iexact=s).first()
    if b:
        return b
    return Building.objects.filter(name__iexact=s).first()


def parse_date(val):
    if not val:
        return date.today()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return date.today()


def _pick_unambiguous_room(qs, student_year=None):
    """Return single matching room, using student_year compatibility to disambiguate across buildings."""
    cnt = qs.count()
    if cnt == 1:
        return qs.first()
    if cnt > 1 and student_year is not None:
        compatible = [r for r in qs.select_related("building") if not r.building_id or r.building.allows_year(student_year)]
        if len(compatible) == 1:
            return compatible[0]
    return None


def find_room(room_str="", block_str="", building=None, student_year=None):
    room_str = str(room_str or "").strip()
    block_str = str(block_str or "").strip()
    b_obj = find_building(building)

    # Support composite room formats like "B1 · G-101" or "B1/G-101"
    for sep in ("·", "/"):
        if sep in room_str:
            b_part, _, rest = room_str.partition(sep)
            maybe_b = find_building(b_part.strip())
            if maybe_b:
                b_obj = maybe_b
                room_str = rest.strip()
                break

    qs = Room.objects.select_related("building")
    if b_obj is not None:
        qs = qs.filter(building=b_obj)

    if block_str and room_str:
        r = _pick_unambiguous_room(qs.filter(block__iexact=block_str, number__iexact=room_str), student_year)
        if r:
            return r

    if not room_str:
        return None

    # Handle "B1-G-101" (3-part prefix)
    if room_str.count("-") >= 2:
        first_part, _, rem = room_str.partition("-")
        maybe_b = find_building(first_part.strip())
        if maybe_b:
            b_part, _, num_part = rem.partition("-")
            r = _pick_unambiguous_room(
                Room.objects.filter(building=maybe_b, block__iexact=b_part.strip(), number__iexact=num_part.strip()),
                student_year,
            )
            if r:
                return r

    if "-" in room_str:
        b, _, n = room_str.partition("-")
        r = _pick_unambiguous_room(qs.filter(block__iexact=b.strip(), number__iexact=n.strip()), student_year)
        if r:
            return r

    if " " in room_str:
        b, n = room_str.split(None, 1)
        r = _pick_unambiguous_room(qs.filter(block__iexact=b.strip(), number__iexact=n.strip()), student_year)
        if r:
            return r

    m = re.match(r"^([a-zA-Z]+)[ -]?(\w+)$", room_str)
    if m:
        b, n = m.group(1), m.group(2)
        r = _pick_unambiguous_room(qs.filter(block__iexact=b, number__iexact=n), student_year)
        if r:
            return r

    r = _pick_unambiguous_room(qs.filter(number__iexact=room_str), student_year)
    if r:
        return r

    return None


def find_student(roll_no="", name=""):
    roll_no = str(roll_no or "").strip()
    if roll_no:
        s = Student.objects.filter(roll_no__iexact=roll_no).select_related("user").first()
        if s:
            return s

    name = str(name or "").strip()
    if name:
        first, last = _split(name)
        if last:
            qs = Student.objects.filter(user__first_name__iexact=first, user__last_name__iexact=last).select_related("user")
        else:
            qs = Student.objects.filter(user__first_name__iexact=first).select_related("user")
        if qs.count() == 1:
            return qs.first()

    return None


@transaction.atomic
def allocate_student_to_room(student, room, start_date=None, vacate_previous=True):
    start_date = start_date or date.today()
    active_alloc = student.allocations.filter(end_date__isnull=True).first()

    if room.is_blacklisted:
        cause = f" ({room.blacklist_reason})" if room.blacklist_reason else ""
        raise ValidationError(f"Room {room} is blacklisted{cause} and cannot accept allocations.")

    if room.building_id and not room.building.allows_year(student.year_of_study):
        raise ValidationError(
            f"Anti-ragging policy violation: {student.year_label} students cannot be allocated to "
            f"{room.building.name} (restricted to {room.building.allowed_years_display})."
        )

    if active_alloc and active_alloc.room_id == room.id:
        if not student.is_active:
            student.is_active = True
            student.save(update_fields=["is_active"])
        return active_alloc, False

    if room.occupied >= room.capacity:
        raise ValidationError(f"Room {room} is full (capacity: {room.capacity}, occupied: {room.occupied}).")

    if active_alloc:
        if vacate_previous:
            end_d = start_date if start_date >= active_alloc.start_date else active_alloc.start_date
            active_alloc.end_date = end_d
            active_alloc.save(update_fields=["end_date"])
        else:
            raise ValidationError("This student already has an active room. Vacate it first.")

    alloc = RoomAllocation(student=student, room=room, start_date=start_date)
    alloc.full_clean()
    alloc.save()

    if not student.is_active:
        student.is_active = True
        student.save(update_fields=["is_active"])

    return alloc, True


def link_or_create_parent(student, parent_name="", parent_phone=""):
    digits = re.sub(r"\D", "", parent_phone or "")
    if digits:
        puser, created = User.objects.get_or_create(username=f"p{digits}", defaults=dict(
            role="parent", phone=parent_phone, first_name=_split(parent_name or "Parent")[0],
            last_name=_split(parent_name or "")[1], must_change_password=True))
        if created:
            puser.set_password(settings.DEFAULT_PASSWORD)
            puser.save()
        elif parent_name:
            first, last = _split(parent_name)
            puser.first_name = first
            puser.last_name = last
            puser.phone = parent_phone
            puser.save(update_fields=["first_name", "last_name", "phone"])
        parent, _ = Parent.objects.get_or_create(user=puser)
        student.parent = parent
        student.save(update_fields=["parent"])
        return parent
    return None


class ImportResult(dict):
    """
    Result container that supports:
    - 2-tuple unpacking: `created, errors = import_rows(...)`
    - Tuple-like indexing: `result[0]` (total count), `result[1]` (errors list)
    - Attribute / Dict access: result.created, result.updated, result.allocated, result.errors
    """
    def __init__(self, created=0, updated=0, allocated=0, already_allocated=0, errors=None):
        errors = errors or []
        super().__init__(
            created=created,
            updated=updated,
            allocated=allocated,
            already_allocated=already_allocated,
            created_students=created,
            errors=errors,
            total=created + updated,
        )
        self.created = created
        self.updated = updated
        self.allocated = allocated
        self.already_allocated = already_allocated
        self.created_students = created
        self.errors = errors
        self.total = created + updated

    def __iter__(self):
        yield self.total
        yield self.errors

    def __len__(self):
        return 2

    def __getitem__(self, item):
        if item == 0:
            return self.total
        elif item == 1:
            return self.errors
        return super().__getitem__(item)


@transaction.atomic
def onboard_student(name, roll_no, course="", phone="", parent_name="", parent_phone="", room=None, start_date=None, year_of_study=1, preferred_room_type=""):
    """Create the student login, the parent login (shared between siblings) and optionally a room."""
    roll_no = (roll_no or "").strip()
    name = (name or "").strip()
    if not name or not roll_no:
        raise ValueError("Name and roll number are required.")
    if User.objects.filter(username=roll_no).exists():
        raise ValueError(f"Roll number {roll_no} already exists.")
    yr = parse_year(year_of_study, default=1)
    pref_rt = parse_room_type(preferred_room_type, default="")
    first, last = _split(name)
    user = User.objects.create_user(username=roll_no, password=settings.DEFAULT_PASSWORD, first_name=first,
                                    last_name=last, role="student", phone=phone, must_change_password=True)
    student = Student.objects.create(user=user, roll_no=roll_no, course=course, year_of_study=yr, preferred_room_type=pref_rt)
    if parent_phone or parent_name:
        link_or_create_parent(student, parent_name, parent_phone)
    if room:
        alloc = RoomAllocation(student=student, room=room, start_date=start_date or date.today())
        alloc.full_clean()
        alloc.save()
    return student


def import_rows(rows):
    """
    Unified import for combined CSV:
    Columns: name, roll_no, course, year_of_study, phone, parent_name, parent_phone, building, room, start_date.
    Handles:
    - New students + parents (with academic year)
    - Existing students updating personal / parent / year details
    - Room allocation (with anti-ragging building validation, capacity validation, and vacating previous room)
    """
    created_count = 0
    updated_count = 0
    allocated_count = 0
    already_allocated_count = 0
    errors = []

    for i, raw_r in enumerate(rows, start=2):
        r = {_normalize_key(k): (v or "").strip() for k, v in raw_r.items() if k}
        roll_no = r.get("roll_no", "")
        name = r.get("name", "")
        room_str = r.get("room", "")
        block_str = r.get("block", "")
        building_str = r.get("building", "")
        course = r.get("course", "")
        year_raw = r.get("year_of_study", "")
        pref_raw = r.get("preferred_room_type", "")
        phone = r.get("phone", "")
        parent_name = r.get("parent_name", "")
        parent_phone = r.get("parent_phone", "")
        start_date = parse_date(r.get("start_date"))

        if not roll_no and not name:
            errors.append(f"Row {i}: Missing student roll number or name.")
            continue

        try:
            with transaction.atomic():
                year_val = parse_year(year_raw, default=1) if year_raw else None
                pref_rt = parse_room_type(pref_raw, default="") if pref_raw else ""
                student = find_student(roll_no=roll_no, name=name)
                if student:
                    # Update existing student
                    if name:
                        first, last = _split(name)
                        if student.user.first_name != first or student.user.last_name != last:
                            student.user.first_name = first
                            student.user.last_name = last
                            student.user.save(update_fields=["first_name", "last_name"])
                    if course:
                        student.course = course
                    if year_val is not None:
                        student.year_of_study = year_val
                    if pref_raw and pref_rt:
                        student.preferred_room_type = pref_rt
                    if not student.is_active:
                        student.is_active = True
                    student.save()
                    if phone and hasattr(student, "user") and student.user:
                        student.user.phone = phone
                        student.user.save(update_fields=["phone"])
                    if parent_phone or parent_name:
                        link_or_create_parent(student, parent_name, parent_phone)
                    updated_count += 1
                else:
                    # Student not found in database
                    if not name:
                        raise ValueError(f"Student with roll no '{roll_no}' not found.")
                    if not roll_no:
                        raise ValueError(f"Roll number is required for student '{name}'.")
                    student = onboard_student(
                        name=name,
                        roll_no=roll_no,
                        course=course,
                        phone=phone,
                        parent_name=parent_name,
                        parent_phone=parent_phone,
                        room=None,
                        year_of_study=year_val if year_val is not None else 1,
                        preferred_room_type=pref_rt,
                    )
                    created_count += 1

                # Handle room allocation if room is provided
                if room_str:
                    room = find_room(room_str, block_str, building=building_str, student_year=student.year_of_study)
                    if not room:
                        raise Room.DoesNotExist(f"Room '{room_str}' not found (use format A-101 or B1 · G-101).")
                    alloc, newly_allocated = allocate_student_to_room(student, room, start_date=start_date)
                    if newly_allocated:
                        allocated_count += 1
                    else:
                        already_allocated_count += 1

        except Room.DoesNotExist as e:
            errors.append(f"Row {i} ({roll_no or name}): {e}")
        except ValidationError as e:
            errors.append(f"Row {i} ({roll_no or name}): {getattr(e, 'messages', [str(e)])[0]}")
        except Exception as e:
            errors.append(f"Row {i} ({roll_no or name}): {getattr(e, 'messages', [str(e)])[0]}")

    return ImportResult(
        created=created_count,
        updated=updated_count,
        allocated=allocated_count,
        already_allocated=already_allocated_count,
        errors=errors,
    )


def import_allocations(rows):
    """Unified allocation import, delegates to import_rows."""
    return import_rows(rows)


def _resolve_bulk_capacity(capacity, room_type=None):
    """Normalize optional room_type and capacity for bulk room creators."""
    resolved_rt = parse_room_type(room_type, default="") if room_type else ""
    if resolved_rt:
        return ROOM_TYPE_CAPACITY[resolved_rt], resolved_rt
    cap = int(capacity or 2)
    if cap <= 0:
        raise ValueError("Room capacity must be greater than 0.")
    return cap, CAPACITY_TO_ROOM_TYPE.get(cap, "2_sharing")


def _create_room_if_absent(building, block, number, capacity, created, skipped, errors, row_prefix="", room_type=None):
    """Create a Room scoped to (building, block, number) or append to skipped/errors."""
    b_obj = find_building(building)
    exists_qs = Room.objects.filter(building=b_obj, block__iexact=block, number__iexact=number)
    label = f"{b_obj.code} · {block}-{number}" if b_obj else f"{block}-{number}"
    if exists_qs.exists():
        skipped.append(label)
        return
    try:
        resolved_rt = parse_room_type(room_type, default="") if room_type else ""
        kwargs = {"building": b_obj, "block": block, "number": number}
        if resolved_rt:
            kwargs["room_type"] = resolved_rt
            kwargs["capacity"] = capacity or ROOM_TYPE_CAPACITY[resolved_rt]
        else:
            kwargs["capacity"] = capacity
        r = Room(**kwargs)
        r.full_clean()
        r.save()
        created.append(r)
    except Exception as e:
        prefix = f"{row_prefix} ({label})" if row_prefix else f"Room {label}"
        errors.append(f"{prefix}: {getattr(e, 'messages', [str(e)])[0]}")


def bulk_create_rooms(block="A", start_number="101", count=None, end_number=None, capacity=2, prefix="", suffix="", building=None, room_type=None):
    """
    Creates a particular amount (count) or range of rooms for a given block and building.
    Block serves as the floor prefix (e.g. G and room 101 displays like B1 · G-101).
    """
    block = (block or "A").strip()
    start_str = str(start_number or "").strip()
    prefix = (prefix or "").strip()
    suffix = (suffix or "").strip()
    b_obj = find_building(building)

    if not start_str:
        raise ValueError("Starting room number is required.")

    # If user passed e.g. "A-101", extract block "A" and start number "101"
    if "-" in start_str:
        b_part, _, n_part = start_str.partition("-")
        if b_part.strip().isalpha():
            block = b_part.strip().upper()
            start_str = n_part.strip()

    m = re.match(r"^([a-zA-Z]+)[ -]?(\d+)$", start_str)
    if m and not prefix:
        block = m.group(1).upper()
        digits = m.group(2)
        start_int = int(digits)
        pad = len(digits) if digits.startswith("0") else 0
    else:
        digits_match = re.search(r"\d+", start_str)
        if not digits_match:
            raise ValueError(f"Starting room number '{start_str}' must contain numeric digits.")
        digits = digits_match.group()
        start_int = int(digits)
        pad = len(digits) if digits.startswith("0") else 0

    block = block.upper()

    if count is not None and int(count) > 0:
        end_int = start_int + int(count) - 1
    elif end_number is not None and str(end_number).strip():
        end_str = str(end_number).strip()
        if "-" in end_str:
            _, _, end_str = end_str.partition("-")
        end_match = re.search(r"\d+", end_str)
        if not end_match:
            raise ValueError(f"Ending room number '{end_str}' must contain numeric digits.")
        end_int = int(end_match.group())
        if end_int < start_int:
            raise ValueError("Ending room number cannot be smaller than starting room number.")
    else:
        raise ValueError("Please provide either the amount of rooms to add (count) or the ending room number.")

    capacity, resolved_rt = _resolve_bulk_capacity(capacity, room_type)

    created, skipped, errors = [], [], []
    for num in range(start_int, end_int + 1):
        num_str = f"{num:0{pad}d}" if pad > 0 else str(num)
        full_number = f"{prefix}{num_str}{suffix}"
        _create_room_if_absent(b_obj, block, full_number, capacity, created, skipped, errors, room_type=resolved_rt)

    return {"created": created, "skipped": skipped, "errors": errors}


def bulk_create_rooms_floors(block="A", start_floor=1, end_floor=3, rooms_per_floor=10, capacity=2, floor_padding=2, building=None, room_type=None):
    """
    Creates rooms floor-by-floor inside a given building.
    Example: floors 1 to 3 with 10 rooms each creates 101..110, 201..210, 301..310.
    """
    block = (block or "A").strip()
    start_fl = int(start_floor or 1)
    end_fl = int(end_floor or 1)
    if end_fl < start_fl:
        raise ValueError("Ending floor cannot be smaller than starting floor.")

    r_per_fl = int(rooms_per_floor or 10)
    if r_per_fl <= 0:
        raise ValueError("Rooms per floor must be greater than 0.")

    capacity, resolved_rt = _resolve_bulk_capacity(capacity, room_type)

    b_obj = find_building(building)
    created, skipped, errors = [], [], []

    for fl in range(start_fl, end_fl + 1):
        for rm in range(1, r_per_fl + 1):
            num_str = f"{fl}{rm:0{floor_padding}d}"
            _create_room_if_absent(b_obj, block, num_str, capacity, created, skipped, errors, room_type=resolved_rt)

    return {"created": created, "skipped": skipped, "errors": errors}


def bulk_create_rooms_from_list(block="A", text="", default_capacity=2, building=None, room_type=None):
    """
    Creates rooms from a comma, semicolon, or newline separated list.
    Supports numbers like '101, 102, 103' or block-included like 'A-101, B-102'.
    """
    block = (block or "A").strip()
    capacity, resolved_rt = _resolve_bulk_capacity(default_capacity, room_type)

    b_obj = find_building(building)
    tokens = re.split(r"[,;\n\r\t]+", text or "")
    created, skipped, errors = [], [], []

    for token in tokens:
        token = token.strip()
        if not token:
            continue
        b = block
        num = token
        if "-" in token:
            b_part, _, n_part = token.partition("-")
            b = b_part.strip() or block
            num = n_part.strip()
        _create_room_if_absent(b_obj, b, num, capacity, created, skipped, errors, room_type=resolved_rt)

    return {"created": created, "skipped": skipped, "errors": errors}


def import_rooms_csv(rows, building=None):
    """
    Imports rooms from CSV rows dict.
    Headers supported: building (optional), block, number (or room), room_type (optional), capacity.
    """
    default_b = find_building(building)
    created, skipped, errors = [], [], []

    for i, raw_r in enumerate(rows, start=2):
        r = {_normalize_key(k): (v or "").strip() for k, v in raw_r.items() if k}
        block = r.get("block", "")
        number = r.get("number", "") or r.get("room", "")
        rt_raw = r.get("room_type", "")
        cap_val = r.get("capacity", "")
        row_b = find_building(r.get("building", "")) if r.get("building") else default_b

        if "-" in number and not block:
            b, _, n = number.partition("-")
            block = b.strip()
            number = n.strip()

        block = block or "A"

        if not number:
            errors.append(f"Row {i}: Missing room number.")
            continue

        resolved_rt = None
        if rt_raw:
            resolved_rt = parse_room_type(rt_raw, default=None)
            if not resolved_rt:
                errors.append(f"Row {i}: Invalid room type '{rt_raw}' (use 1 Sharing, 2 Sharing, or 3 Sharing).")
                continue

        if cap_val:
            try:
                capacity = int(cap_val)
                if capacity <= 0:
                    raise ValueError("Capacity must be positive.")
            except ValueError:
                errors.append(f"Row {i}: Invalid capacity '{cap_val}'.")
                continue
        elif resolved_rt:
            capacity = ROOM_TYPE_CAPACITY[resolved_rt]
        else:
            capacity = 2

        _create_room_if_absent(
            row_b, block, number, capacity, created, skipped, errors,
            row_prefix=f"Row {i}", room_type=resolved_rt,
        )

    return {"created": created, "skipped": skipped, "errors": errors}



def calculate_student_monthly_fee(student, year, month, config=None, pro_rata=False):
    """
    Calculates monthly hostel and mess fee for a student.
    - When pro_rata=False (default): bills full calendar month tiered rent and food charges.
    - When pro_rata=True: intersects the billing month with RoomAllocation.start_date..end_date
      intervals and pro-rates both daily rent and food across active residence days.
    - Mess cut: checks consecutive absent days >= mess_cut_min_days.
    """
    if config is None:
        config = FeeConfig.get_config()

    _, num_days = calendar.monthrange(year, month)
    start_date = date(year, month, 1)
    end_date = date(year, month, num_days)

    day_room_map = {}
    if pro_rata:
        allocs = list(
            student.allocations.filter(start_date__lte=end_date)
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=start_date))
            .select_related("room")
            .order_by("start_date", "id")
        )
        for a in allocs:
            ov_start = max(a.start_date, start_date)
            ov_end = min(a.end_date or end_date, end_date)
            for ord_day in range(ov_start.toordinal(), ov_end.toordinal() + 1):
                day_room_map[date.fromordinal(ord_day)] = a.room

    # Attendance map for the month
    att_qs = student.attendance.filter(date__gte=start_date, date__lte=end_date)
    att_map = {a.date: a.status for a in att_qs}

    # Detect absent streaks
    absent_types = {"A"}
    if config.count_leaves:
        absent_types.add("L")

    all_streaks = []
    current_streak = []

    for day_num in range(1, num_days + 1):
        cur_date = date(year, month, day_num)
        in_residence = (cur_date in day_room_map) if pro_rata else True
        st = att_map.get(cur_date)
        if in_residence and st in absent_types:
            current_streak.append(cur_date)
        else:
            if current_streak:
                all_streaks.append(current_streak)
                current_streak = []
    if current_streak:
        all_streaks.append(current_streak)

    min_days = max(1, config.mess_cut_min_days)
    qualifying_streaks = [s for s in all_streaks if len(s) >= min_days]
    under_threshold_streaks = [s for s in all_streaks if len(s) < min_days]

    # Calculate mess cut days
    if config.mess_cut_mode == "per_streak":
        # 1 day cut per 3 consecutive absent days
        mess_cut_days = sum(len(s) // min_days for s in qualifying_streaks)
    else:
        # Full cut for every day in a qualifying consecutive streak
        mess_cut_days = sum(len(s) for s in qualifying_streaks)

    room_obj = student.room
    food_rate = Decimal(str(config.food_rate_per_day))
    full_rent_amount = Decimal(str(config.get_rent_for_room(room_obj)))

    if pro_rata:
        active_days = len(day_room_map)
        if active_days > 0:
            room_day_counts = {}
            for rm in day_room_map.values():
                room_day_counts[rm] = room_day_counts.get(rm, 0) + 1
            rent_amount = sum(
                (
                    (Decimal(days_cnt) * Decimal(str(config.get_rent_for_room(rm))) / Decimal(num_days))
                    for rm, days_cnt in room_day_counts.items()
                ),
                Decimal("0.00"),
            ).quantize(Decimal("0.01"))
            food_amount = (Decimal(active_days) * food_rate).quantize(Decimal("0.01"))
            distinct_labels = {rm.room_type_label for rm in room_day_counts if rm is not None}
            if len(distinct_labels) > 1:
                room_type_label = "Mixed Tiers (Pro-Rata)"
            elif len(distinct_labels) == 1:
                room_type_label = next(iter(distinct_labels))
            else:
                room_type_label = "Unallocated"
            first_d = min(day_room_map.keys())
            last_d = max(day_room_map.keys())
            stay_period_display = f"{first_d.strftime('%d %b')} - {last_d.strftime('%d %b')} ({active_days}/{num_days}d)"
        else:
            rent_amount = Decimal("0.00")
            food_amount = Decimal("0.00")
            room_type_label = room_obj.room_type_label if room_obj else "Unallocated"
            stay_period_display = f"0/{num_days}d (No active allocation)"
    else:
        active_days = num_days
        rent_amount = full_rent_amount
        room_type_label = room_obj.room_type_label if room_obj else "Unallocated"
        food_amount = Decimal(str(round(Decimal(num_days) * food_rate, 2)))
        stay_period_display = f"Full Month ({num_days}/{num_days}d)"

    mess_cut_rate = Decimal(str(config.mess_cut_rate_per_day))
    mess_cut_amount = Decimal(str(round(Decimal(mess_cut_days) * mess_cut_rate, 2)))
    total_amount = max(Decimal("0.00"), rent_amount + food_amount - mess_cut_amount)

    qualifying_details = []
    for s in qualifying_streaks:
        if len(s) == 1:
            qualifying_details.append(f"{s[0].strftime('%d %b')}")
        else:
            qualifying_details.append(f"{s[0].strftime('%d %b')}–{s[-1].strftime('%d %b')} ({len(s)} consecutive days)")

    under_threshold_details = []
    for s in under_threshold_streaks:
        if len(s) == 1:
            under_threshold_details.append(f"{s[0].strftime('%d %b')}")
        else:
            under_threshold_details.append(f"{s[0].strftime('%d %b')}–{s[-1].strftime('%d %b')} ({len(s)} days)")

    return {
        "year": year,
        "month": month,
        "month_str": f"{year:04d}-{month:02d}",
        "month_label": date(year, month, 1).strftime("%B %Y"),
        "num_days": num_days,
        "pro_rata": bool(pro_rata),
        "active_days": active_days,
        "stay_period_display": stay_period_display,
        "billing_mode_label": "Pro-Rata" if pro_rata else "Full Month",
        "room_type": room_type_label,
        "rent_amount": rent_amount,
        "full_rent_amount": full_rent_amount,
        "food_rate": food_rate,
        "food_amount": food_amount,
        "total_absent_days": sum(len(s) for s in all_streaks),
        "qualifying_streaks": qualifying_streaks,
        "qualifying_details": qualifying_details,
        "under_threshold_details": under_threshold_details,
        "mess_cut_days": mess_cut_days,
        "mess_cut_rate": mess_cut_rate,
        "mess_cut_amount": mess_cut_amount,
        "total_amount": total_amount,
    }


def notify_user(recipient, title, message, category="general", link="", actor=None):
    from .models import Notification
    if not recipient:
        return None
    return Notification.objects.create(
        recipient=recipient,
        actor=actor,
        category=category,
        title=title,
        message=message,
        link=link,
    )


def notify_users(recipients, title, message, category="general", link="", actor=None):
    from .models import Notification
    objs = []
    seen = set()
    for r in recipients:
        if r and r.pk not in seen:
            seen.add(r.pk)
            objs.append(
                Notification(
                    recipient=r,
                    actor=actor,
                    category=category,
                    title=title,
                    message=message,
                    link=link,
                )
            )
    if objs:
        return Notification.objects.bulk_create(objs)
    return []


def scoped_staff_for_student(student):
    """Return Admins, Head Wardens, and only the building warden assigned to this resident's building."""
    bld = student.building
    if bld is not None:
        return list(
            User.objects.filter(
                Q(role="admin") | Q(role="warden", assigned_building__isnull=True) | Q(role="warden", assigned_building=bld),
                is_active=True,
            )
        )
    compat_bld_ids = [b.pk for b in Building.objects.all() if b.allows_year(student.year_of_study)]
    return list(
        User.objects.filter(
            Q(role="admin") | Q(role="warden", assigned_building__isnull=True) | Q(role="warden", assigned_building_id__in=compat_bld_ids),
            is_active=True,
        )
    )


def _gate_stakeholders(student):
    targets = [student.user]
    if student.parent and student.parent.user:
        targets.append(student.parent.user)
    return targets


def sync_overdue_gate_passes(qs=None):
    """Automatically promote Checked Out passes past expected_return_at to Late status."""
    base = qs if qs is not None else GatePass.objects.all()
    return base.filter(
        status="Checked Out",
        actual_return_at__isnull=True,
        expected_return_at__lt=timezone.now(),
    ).update(status="Late")


@transaction.atomic
def perform_gate_checkout(gate_pass, actor=None):
    """Mark an Approved GatePass Checked Out and notify student and parent immediately."""
    if gate_pass.student.is_currently_suspended:
        raise ValidationError("Resident access is currently suspended; gate check-out is blocked.")
    if gate_pass.status != "Approved":
        raise ValidationError("Only Approved gate passes can be checked out at the gate.")
    now = timezone.now()
    gate_pass.out_at = now
    gate_pass.status = "Checked Out"
    gate_pass.save(update_fields=["out_at", "status"])
    exp_local = timezone.localtime(gate_pass.expected_return_at).strftime("%d %b %Y, %I:%M %p")
    out_local = timezone.localtime(now).strftime("%d %b %Y, %I:%M %p")
    notify_users(
        recipients=_gate_stakeholders(gate_pass.student),
        title=f"Gate Pass Checked Out: {gate_pass.student.user.display_name}",
        message=(
            f"{gate_pass.pass_code} ({gate_pass.get_pass_type_display()}) checked out at {out_local}. "
            f"Expected return: {exp_local}."
        ),
        category="gate",
        link="/me/gate-pass/",
        actor=actor,
    )
    return gate_pass


@transaction.atomic
def perform_gate_checkin(gate_pass, actor=None):
    """Record resident check-in, detect curfew lateness, and notify student and parent."""
    if gate_pass.status not in ("Checked Out", "Late") or gate_pass.actual_return_at is not None:
        raise ValidationError("Only active Checked Out or Late passes can be checked in.")
    now = timezone.now()
    gate_pass.actual_return_at = now
    is_late = bool(gate_pass.expected_return_at and now > gate_pass.expected_return_at)
    gate_pass.status = "Late" if is_late else "Returned"
    gate_pass.save(update_fields=["actual_return_at", "status"])

    in_local = timezone.localtime(now).strftime("%d %b %Y, %I:%M %p")
    if is_late:
        title = f"Late Curfew Return: {gate_pass.student.user.display_name}"
        msg = f"{gate_pass.pass_code} returned at {in_local} ({gate_pass.overdue_display})."
    else:
        title = f"Returned to Hostel: {gate_pass.student.user.display_name}"
        msg = f"{gate_pass.pass_code} checked back in on time at {in_local}."
    notify_users(
        recipients=_gate_stakeholders(gate_pass.student),
        title=title,
        message=msg,
        category="gate",
        link="/me/gate-pass/",
        actor=actor,
    )
    return gate_pass


@transaction.atomic
def log_visitor_checkin(student, visitor_name, relation, phone, purpose, id_proof_last4="", actor=None):
    """Log a new visitor entry for a student and notify the resident."""
    v = VisitorLog(
        student=student,
        visitor_name=(visitor_name or "").strip(),
        relation=(relation or "").strip(),
        phone=(phone or "").strip(),
        purpose=(purpose or "").strip(),
        id_proof_last4=(id_proof_last4 or "").strip(),
        checked_in_at=timezone.now(),
        recorded_by=actor,
    )
    v.full_clean()
    v.save()
    notify_user(
        recipient=student.user,
        title=f"Visitor Checked In: {v.visitor_name}",
        message=f"{v.visitor_name} ({v.relation}) checked in at hostel gate. Purpose: {v.purpose}.",
        category="gate",
        link="/me/gate-pass/",
        actor=actor,
    )
    return v


@transaction.atomic
def perform_visitor_checkout(visitor, actor=None):
    """Record check-out timestamp for an active VisitorLog entry."""
    if visitor.checked_out_at is not None:
        raise ValidationError("This visitor has already checked out.")
    visitor.checked_out_at = timezone.now()
    visitor.save(update_fields=["checked_out_at"])
    return visitor


@transaction.atomic
def transfer_student_room(student, target_room, transfer_date=None, actor=None, update_preference=False, notify=True):
    """
    Atomically close the student's active RoomAllocation (end_date=transfer_date)
    and open a new RoomAllocation (start_date=transfer_date) in target_room.
    """
    transfer_date = transfer_date or date.today()
    target_room = Room.objects.select_related("building").get(pk=target_room.pk)

    if target_room.is_blacklisted:
        cause = f" ({target_room.blacklist_reason})" if target_room.blacklist_reason else ""
        raise ValidationError(f"Room {target_room} is blacklisted{cause} and cannot accept transfers.")

    if target_room.building_id and not target_room.building.allows_year(student.year_of_study):
        raise ValidationError(
            f"Anti-ragging policy violation: {student.year_label} students cannot reside in "
            f"{target_room.building.name} (restricted to {target_room.building.allowed_years_display})."
        )

    active_alloc = student.allocations.select_related("room__building").filter(end_date__isnull=True).first()
    if active_alloc and active_alloc.room_id == target_room.pk:
        raise ValidationError(f"{student.user.display_name} is already allocated to Room {target_room}.")

    if active_alloc and transfer_date < active_alloc.start_date:
        raise ValidationError(
            f"Transfer date ({transfer_date}) cannot be earlier than current room start date ({active_alloc.start_date})."
        )

    if target_room.occupied >= target_room.capacity:
        raise ValidationError(
            f"Room {target_room} is full (capacity: {target_room.capacity}, occupied: {target_room.occupied})."
        )

    old_room = active_alloc.room if active_alloc else None
    if active_alloc:
        active_alloc.end_date = transfer_date
        active_alloc.save(update_fields=["end_date"])

    new_alloc = RoomAllocation(student=student, room=target_room, start_date=transfer_date)
    new_alloc.full_clean()
    new_alloc.save()

    fields_to_update = []
    if not student.is_active:
        student.is_active = True
        fields_to_update.append("is_active")
    if update_preference and target_room.room_type and student.preferred_room_type != target_room.room_type:
        student.preferred_room_type = target_room.room_type
        fields_to_update.append("preferred_room_type")
    if fields_to_update:
        student.save(update_fields=fields_to_update)

    if notify:
        cfg = FeeConfig.get_config()
        new_rent = cfg.get_rent_for_room(target_room)
        from_label = str(old_room) if old_room else "Unallocated"
        notify_users(
            recipients=_gate_stakeholders(student),
            title=f"Room Transferred: {target_room}",
            message=(
                f"{student.user.display_name} has been transferred from {from_label} to Room {target_room} "
                f"({target_room.room_type_label}, ₹{new_rent:,.0f}/mo) effective {transfer_date}."
            ),
            category="room_change",
            link="/me/room-change/",
            actor=actor,
        )
    return old_room, new_alloc


def _compatible_promotion_rooms(to_year):
    """Return sorted pool dicts for non-blacklisted vacant rooms allowing `to_year`."""
    cfg = FeeConfig.get_config()
    active_counts = {}
    for rid in RoomAllocation.objects.filter(end_date__isnull=True).values_list("room_id", flat=True):
        active_counts[rid] = active_counts.get(rid, 0) + 1

    rooms = list(Room.objects.select_related("building").filter(is_blacklisted=False))
    pool = []
    for r in rooms:
        if r.building_id and not r.building.allows_year(to_year):
            continue
        occ = active_counts.get(r.pk, 0)
        rem = max(0, r.capacity - occ)
        if rem > 0:
            pool.append({
                "room": r,
                "remaining": rem,
                "rent": cfg.get_rent_for_room(r),
            })
    pool.sort(key=lambda item: (
        item["room"].building.code if item["room"].building else "",
        item["room"].room_type,
        item["room"].block,
        item["room"].number,
    ))
    return pool


def _pick_promotion_room(student, pool, allow_fallback=False):
    """Pick first matching vacant room for student's preferred_room_type (optional fallback)."""
    pref = (student.preferred_room_type or "").strip()
    for item in pool:
        if item["remaining"] <= 0:
            continue
        if not pref or item["room"].room_type == pref:
            item["remaining"] -= 1
            return item["room"], item["rent"], ("exact" if pref else "any")
    if allow_fallback:
        for item in pool:
            if item["remaining"] > 0:
                item["remaining"] -= 1
                return item["room"], item["rent"], "fallback"
    return None, None, "unmatched"


def preview_academic_promotion(
    from_year,
    to_year=None,
    building=None,
    auto_assign=True,
    allow_fallback=False,
    effective_date=None,
):
    """
    Build a dry-run preview for promoting active `from_year` students to `to_year`,
    highlighting incompatible building allocations (e.g., B1 1st-year block) and
    projected B2 auto-assignments matching preferred_room_type.
    """
    from_year = int(from_year)
    to_year = int(to_year) if to_year is not None else from_year + 1
    if from_year not in (1, 2, 3) or to_year not in (2, 3, 4) or to_year <= from_year:
        raise ValidationError("Invalid academic year promotion range.")

    effective_date = effective_date or date.today()
    bld_obj = find_building(building) if building else None

    students_qs = list(
        Student.objects.filter(is_active=True, year_of_study=from_year)
        .select_related("user", "parent__user")
        .order_by("roll_no")
    )
    active_allocs = {
        a.student_id: a
        for a in RoomAllocation.objects.filter(
            student__in=students_qs, end_date__isnull=True
        ).select_related("room__building")
    }

    if bld_obj is not None:
        filtered = []
        for s in students_qs:
            a = active_allocs.get(s.pk)
            if a and a.room.building_id == bld_obj.pk:
                filtered.append(s)
            elif not a and bld_obj.allows_year(s.year_of_study):
                filtered.append(s)
        students_qs = filtered

    pool = _compatible_promotion_rooms(to_year)
    total_free_beds = sum(item["remaining"] for item in pool)
    cfg = FeeConfig.get_config()

    rows = []
    incompatible_count = 0
    keep_count = 0
    unallocated_count = 0
    auto_assigned_count = 0
    fallback_count = 0
    remaining_unassigned_count = 0

    for s in students_qs:
        cur_alloc = active_allocs.get(s.pk)
        cur_room = cur_alloc.room if cur_alloc else None
        incompatible = bool(
            cur_room and cur_room.building_id and not cur_room.building.allows_year(to_year)
        )
        if incompatible:
            incompatible_count += 1
            action_kind = "vacate_reassign"
        elif cur_room is not None:
            keep_count += 1
            action_kind = "keep_compatible"
        else:
            unallocated_count += 1
            action_kind = "unallocated"

        projected_room = None
        projected_rent = None
        match_status = "manual"
        if action_kind == "keep_compatible":
            projected_room = cur_room
            projected_rent = cfg.get_rent_for_room(cur_room)
            match_status = "kept"
        elif auto_assign:
            projected_room, projected_rent, match_status = _pick_promotion_room(
                s, pool, allow_fallback=allow_fallback
            )
            if projected_room is not None:
                auto_assigned_count += 1
                if match_status == "fallback":
                    fallback_count += 1
            else:
                remaining_unassigned_count += 1
        else:
            remaining_unassigned_count += 1

        rows.append({
            "student": s,
            "current_alloc": cur_alloc,
            "current_room": cur_room,
            "incompatible": incompatible,
            "action_kind": action_kind,
            "projected_room": projected_room,
            "projected_rent": projected_rent,
            "match_status": match_status,
        })

    year_labels = dict(Student.YEAR_CHOICES)
    needing_beds = incompatible_count + unallocated_count
    return {
        "from_year": from_year,
        "to_year": to_year,
        "from_label": year_labels.get(from_year, f"Year {from_year}"),
        "to_label": year_labels.get(to_year, f"Year {to_year}"),
        "building": bld_obj,
        "effective_date": effective_date,
        "auto_assign": bool(auto_assign),
        "allow_fallback": bool(allow_fallback),
        "rows": rows,
        "total_students": len(rows),
        "incompatible_count": incompatible_count,
        "keep_count": keep_count,
        "unallocated_count": unallocated_count,
        "auto_assigned_count": auto_assigned_count,
        "fallback_count": fallback_count,
        "remaining_unassigned_count": remaining_unassigned_count,
        "needing_beds": needing_beds,
        "total_compatible_free_beds": total_free_beds,
        "capacity_shortfall": max(0, needing_beds - total_free_beds),
    }


@transaction.atomic
def execute_academic_promotion(
    student_ids,
    from_year,
    to_year=None,
    auto_assign=True,
    allow_fallback=False,
    effective_date=None,
    actor=None,
):
    """
    Atomically promote selected `from_year` students to `to_year`:
    vacate incompatible building allocations, increment year_of_study,
    and optionally auto-assign compatible vacant rooms by preferred_room_type.
    """
    from_year = int(from_year)
    to_year = int(to_year) if to_year is not None else from_year + 1
    if from_year not in (1, 2, 3) or to_year not in (2, 3, 4) or to_year <= from_year:
        raise ValidationError("Invalid academic year promotion range.")
    if not student_ids:
        raise ValidationError("Select at least one student to promote.")

    effective_date = effective_date or date.today()
    students = list(
        Student.objects.filter(pk__in=student_ids, is_active=True, year_of_study=from_year)
        .select_related("user", "parent__user")
        .order_by("roll_no")
    )
    if not students:
        raise ValidationError("No eligible active students found in the selected academic year.")

    active_allocs = {
        a.student_id: a
        for a in RoomAllocation.objects.filter(
            student__in=students, end_date__isnull=True
        ).select_related("room__building")
    }
    pool = _compatible_promotion_rooms(to_year) if auto_assign else []
    year_labels = dict(Student.YEAR_CHOICES)
    to_label = year_labels.get(to_year, f"Year {to_year}")

    promoted_count = 0
    vacated_count = 0
    assigned_count = 0
    kept_count = 0
    unassigned_names = []

    for s in students:
        cur_alloc = active_allocs.get(s.pk)
        cur_room = cur_alloc.room if cur_alloc else None
        incompatible = bool(
            cur_room and cur_room.building_id and not cur_room.building.allows_year(to_year)
        )
        old_room_label = str(cur_room) if cur_room else ""

        if cur_alloc and incompatible:
            end_d = effective_date if effective_date >= cur_alloc.start_date else cur_alloc.start_date
            cur_alloc.end_date = end_d
            cur_alloc.save(update_fields=["end_date"])
            vacated_count += 1
            cur_alloc = None

        s.year_of_study = to_year
        s.save(update_fields=["year_of_study"])
        promoted_count += 1

        if cur_alloc is not None:
            kept_count += 1
            notify_users(
                recipients=_gate_stakeholders(s),
                title=f"Promoted to {to_label}",
                message=f"{s.user.display_name} has been promoted to {to_label} and retains Room {cur_alloc.room}.",
                category="room_change",
                link="/me/room-change/",
                actor=actor,
            )
            continue

        assigned_room = None
        assigned_rent = None
        if auto_assign:
            assigned_room, assigned_rent, _ = _pick_promotion_room(
                s, pool, allow_fallback=allow_fallback
            )

        if assigned_room is not None:
            new_alloc = RoomAllocation(student=s, room=assigned_room, start_date=effective_date)
            new_alloc.full_clean()
            new_alloc.save()
            assigned_count += 1
            vac_note = f" (vacated {old_room_label})" if old_room_label else ""
            notify_users(
                recipients=_gate_stakeholders(s),
                title=f"Promoted to {to_label}: Room {assigned_room}",
                message=(
                    f"{s.user.display_name} promoted to {to_label}{vac_note} and assigned to "
                    f"Room {assigned_room} ({assigned_room.room_type_label}, ₹{assigned_rent:,.0f}/mo)."
                ),
                category="room_change",
                link="/me/room-change/",
                actor=actor,
            )
        else:
            unassigned_names.append(f"{s.user.display_name} ({s.roll_no})")
            vac_note = f"Room {old_room_label} has been vacated. " if old_room_label else ""
            notify_users(
                recipients=_gate_stakeholders(s),
                title=f"Promoted to {to_label}",
                message=(
                    f"{s.user.display_name} has been promoted to {to_label}. "
                    f"{vac_note}Senior block room assignment is pending."
                ),
                category="room_change",
                link="/me/room-change/",
                actor=actor,
            )

    return {
        "from_year": from_year,
        "to_year": to_year,
        "to_label": to_label,
        "promoted_count": promoted_count,
        "vacated_count": vacated_count,
        "assigned_count": assigned_count,
        "kept_count": kept_count,
        "unassigned_count": len(unassigned_names),
        "unassigned_names": unassigned_names,
    }


@transaction.atomic
def submit_room_change_request(student, requested_room_type, reason, actor=None):
    """Create a pending RoomChangeRequest with current/requested rent snapshot and notify staff."""
    if student.is_currently_suspended:
        raise ValidationError("Resident access is currently suspended. Room change requests are disabled.")
    if requested_room_type not in ROOM_TYPE_CAPACITY:
        raise ValidationError("Please select a valid sharing type (1 Sharing, 2 Sharing, or 3 Sharing).")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Please provide a brief reason for your room sharing change request.")

    cur_room = student.room
    if cur_room and cur_room.room_type == requested_room_type:
        raise ValidationError(f"You already reside in a {cur_room.room_type_label} room ({cur_room}).")

    cfg = FeeConfig.get_config()
    cur_rt = cur_room.room_type if cur_room else (student.preferred_room_type or "")
    cur_rent = cfg.get_rent_for_room(cur_room) if cur_room else cfg.get_rent_for_type(cur_rt)
    req_rent = cfg.get_rent_for_type(requested_room_type)

    rc = RoomChangeRequest(
        student=student,
        current_room=cur_room,
        current_room_type=cur_rt,
        requested_room_type=requested_room_type,
        current_monthly_rent=cur_rent,
        requested_monthly_rent=req_rent,
        reason=reason,
        status="Pending",
    )
    rc.full_clean()
    rc.save()

    notify_users(
        recipients=scoped_staff_for_student(student),
        title=f"Room Change Request {rc.request_code}: {student.user.display_name}",
        message=(
            f"{student.user.display_name} ({student.roll_no}) requested "
            f"{rc.current_tier_label} -> {rc.requested_tier_label} ({rc.rent_difference_display}). "
            f"Reason: {rc.reason}"
        ),
        category="room_change",
        link="/room-changes/",
        actor=actor or student.user,
    )
    if student.parent and student.parent.user:
        notify_user(
            recipient=student.parent.user,
            title=f"Room Change Requested: {rc.request_code}",
            message=(
                f"{student.user.display_name} requested {rc.current_tier_label} -> "
                f"{rc.requested_tier_label} ({rc.rent_difference_display})."
            ),
            category="room_change",
            link="/me/room-change/",
            actor=actor or student.user,
        )
    return rc


@transaction.atomic
def approve_room_change_request(room_change, target_room, actor=None, staff_note="", transfer_date=None):
    """Approve a pending RoomChangeRequest, atomically transfer to target_room, and notify stakeholders."""
    if room_change.status != "Pending":
        raise ValidationError(f"{room_change.request_code} is already {room_change.status}.")
    if room_change.student.is_currently_suspended:
        raise ValidationError(
            f"{room_change.student.user.display_name} is suspended and cannot be transferred."
        )

    target_room = Room.objects.select_related("building").get(pk=target_room.pk)
    if target_room.room_type != room_change.requested_room_type:
        raise ValidationError(
            f"Room {target_room} is {target_room.room_type_label}, which does not match "
            f"requested {room_change.requested_tier_label}."
        )

    old_room, _ = transfer_student_room(
        room_change.student,
        target_room,
        transfer_date=transfer_date,
        actor=actor,
        update_preference=True,
        notify=False,
    )

    room_change.status = "Approved"
    room_change.target_room = target_room
    room_change.staff_note = (staff_note or "").strip()
    room_change.reviewed_by = actor
    room_change.reviewed_at = timezone.now()
    room_change.save(update_fields=["status", "target_room", "staff_note", "reviewed_by", "reviewed_at"])

    from_label = str(old_room) if old_room else "Unallocated"
    note_txt = f" Note: {room_change.staff_note}" if room_change.staff_note else ""
    notify_users(
        recipients=_gate_stakeholders(room_change.student),
        title=f"Room Change Approved: {room_change.request_code}",
        message=(
            f"{room_change.student.user.display_name} transferred from {from_label} to Room {target_room} "
            f"({target_room.room_type_label}, {room_change.rent_difference_display}).{note_txt}"
        ),
        category="room_change",
        link="/me/room-change/",
        actor=actor,
    )
    return room_change


@transaction.atomic
def reject_room_change_request(room_change, actor=None, staff_note=""):
    """Reject a pending RoomChangeRequest and notify student & parent."""
    if room_change.status != "Pending":
        raise ValidationError(f"{room_change.request_code} is already {room_change.status}.")
    room_change.status = "Rejected"
    room_change.staff_note = (staff_note or "").strip()
    room_change.reviewed_by = actor
    room_change.reviewed_at = timezone.now()
    room_change.save(update_fields=["status", "staff_note", "reviewed_by", "reviewed_at"])

    note_txt = f" Reason: {room_change.staff_note}" if room_change.staff_note else ""
    notify_users(
        recipients=_gate_stakeholders(room_change.student),
        title=f"Room Change Declined: {room_change.request_code}",
        message=(
            f"Request {room_change.request_code} ({room_change.current_tier_label} -> "
            f"{room_change.requested_tier_label}) was not approved.{note_txt}"
        ),
        category="room_change",
        link="/me/room-change/",
        actor=actor,
    )
    return room_change


@transaction.atomic
def cancel_room_change_request(room_change, actor=None):
    """Cancel a student's own Pending RoomChangeRequest."""
    if room_change.status != "Pending":
        raise ValidationError("Only Pending room change requests can be cancelled.")
    room_change.status = "Cancelled"
    room_change.save(update_fields=["status"])
    return room_change


@transaction.atomic
def record_security_deposit(student, amount=None, paid_on=None, payment_method="Cash", reference="", actor=None):
    """Record a refundable admission caution/security deposit for a student."""
    amt = Decimal(str(amount if amount is not None else "5000.00"))
    paid_on = paid_on or date.today()
    valid_methods = dict(PAYMENT_METHOD_CHOICES)
    if payment_method not in valid_methods:
        raise ValidationError("Select a valid payment method (Cash, UPI, Bank Transfer, or Cheque).")
    if SecurityDeposit.objects.filter(student=student, status__in=["Held", "Partially Refunded"]).exists():
        raise ValidationError(f"{student.user.display_name} already has an active held security deposit.")

    dep = SecurityDeposit(
        student=student,
        amount=amt,
        paid_on=paid_on,
        payment_method=payment_method,
        reference=(reference or "").strip(),
        status="Held",
        recorded_by=actor,
    )
    dep.full_clean()
    dep.save()

    notify_users(
        recipients=_gate_stakeholders(student),
        title=f"Caution Deposit Recorded: {dep.receipt_no}",
        message=f"Security deposit of ₹{dep.amount:,.2f} received via {dep.payment_method} for {student.user.display_name}.",
        category="fee",
        link="/me/fees/",
        actor=actor,
    )
    return dep


@transaction.atomic
def log_deposit_deduction(deposit, reason, amount, incurred_on=None, actor=None):
    """Log an itemized damage/key-loss deduction against an active SecurityDeposit."""
    if deposit.status not in ("Held", "Partially Refunded"):
        raise ValidationError(f"Cannot deduct from {deposit.receipt_no} (status: {deposit.status}).")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Deduction reason is required.")
    amt = Decimal(str(amount))
    incurred_on = incurred_on or date.today()

    max_deductible = max(Decimal("0.00"), Decimal(deposit.amount) - Decimal(deposit.deduction_amount) - Decimal(deposit.refund_amount))
    if amt <= 0 or amt > max_deductible:
        raise ValidationError(f"Deduction must be between ₹0.01 and ₹{max_deductible:,.2f}.")

    ded = DepositDeduction(
        deposit=deposit,
        reason=reason,
        amount=amt,
        incurred_on=incurred_on,
        recorded_by=actor,
    )
    ded.full_clean()
    ded.save()

    all_deds = list(deposit.deductions.all())
    deposit.deduction_amount = sum((d.amount for d in all_deds), Decimal("0.00"))
    deposit.deduction_notes = "; ".join(f"{d.reason} (₹{d.amount:,.0f})" for d in all_deds)[:255]
    update_fields = ["deduction_amount", "deduction_notes"]
    if deposit.deduction_amount >= deposit.amount and deposit.refund_amount == 0:
        deposit.status = "Forfeited"
        deposit.refunded_on = incurred_on
        deposit.processed_by = actor
        update_fields.extend(["status", "refunded_on", "processed_by"])
    deposit.save(update_fields=update_fields)

    notify_users(
        recipients=_gate_stakeholders(deposit.student),
        title=f"Deposit Deduction Logged: {deposit.receipt_no}",
        message=(
            f"₹{amt:,.2f} deducted for '{reason}' from {deposit.student.user.display_name}'s caution deposit. "
            f"Remaining refundable balance: ₹{deposit.pending_refund_balance:,.2f}."
        ),
        category="fee",
        link="/me/fees/",
        actor=actor,
    )
    return ded


@transaction.atomic
def process_deposit_refund(deposit, refund_amount=None, refund_method="Bank Transfer", refund_reference="", refunded_on=None, actor=None):
    """Process full or partial checkout refund/clearance on a SecurityDeposit."""
    if deposit.status not in ("Held", "Partially Refunded"):
        raise ValidationError(f"Deposit {deposit.receipt_no} is already closed ({deposit.status}).")
    valid_methods = dict(PAYMENT_METHOD_CHOICES)
    if refund_method not in valid_methods:
        raise ValidationError("Select a valid refund payment method.")
    refunded_on = refunded_on or date.today()
    avail = deposit.pending_refund_balance

    if refund_amount is None:
        amt = avail
    else:
        amt = Decimal(str(refund_amount))

    if amt < 0 or amt > avail:
        raise ValidationError(f"Refund amount cannot exceed pending refundable balance of ₹{avail:,.2f}.")
    if avail > 0 and amt == 0:
        raise ValidationError("Enter a positive refund amount to settle available refundable balance.")

    deposit.refund_amount = Decimal(deposit.refund_amount or 0) + amt
    deposit.refund_method = refund_method
    deposit.refund_reference = (refund_reference or "").strip()
    deposit.refunded_on = refunded_on
    deposit.processed_by = actor

    if deposit.refund_amount == 0 and deposit.deduction_amount >= deposit.amount:
        deposit.status = "Forfeited"
    elif deposit.pending_refund_balance <= 0:
        deposit.status = "Refunded"
    else:
        deposit.status = "Partially Refunded"

    deposit.full_clean()
    deposit.save()

    notify_users(
        recipients=_gate_stakeholders(deposit.student),
        title=f"Caution Deposit {deposit.status}: {deposit.receipt_no}",
        message=(
            f"Clearance settled for {deposit.student.user.display_name}: Refunded ₹{deposit.refund_amount:,.2f} "
            f"(Deductions: ₹{deposit.deduction_amount:,.2f}) via {deposit.refund_method or refund_method}."
        ),
        category="fee",
        link="/me/fees/",
        actor=actor,
    )
    return deposit

