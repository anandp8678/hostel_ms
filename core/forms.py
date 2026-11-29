from datetime import date, timedelta
import re

from django import forms
from django.utils import timezone

from . import models as m
from .services import onboard_student


class BS:
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        for f in self.fields.values():
            w = f.widget
            if isinstance(w, (forms.CheckboxInput,)):
                w.attrs["class"] = "form-check-input"
            elif isinstance(w, forms.CheckboxSelectMultiple):
                w.attrs["class"] = "list-unstyled mb-0"
            elif isinstance(w, forms.Select):
                w.attrs["class"] = "form-select"
            else:
                w.attrs["class"] = "form-control"
            if isinstance(w, forms.DateTimeInput):
                w.input_type = "datetime-local"
                w.format = "%Y-%m-%dT%H:%M"
            elif isinstance(w, forms.DateInput):
                w.input_type = "date"
                w.format = "%Y-%m-%d"


class DateMixin:
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        for f in self.fields.values():
            if isinstance(f, forms.DateTimeField):
                f.widget = forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"})
                f.input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"]
            elif isinstance(f, forms.DateField):
                f.widget = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


class MF(BS, DateMixin, forms.ModelForm):
    pass


class BuildingForm(MF):
    allowed_years_choices = forms.MultipleChoiceField(
        choices=m.Building.YEAR_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="Allowed Academic Years",
        help_text="Select which student years may reside here (ignored and locked to 1st Year if '1st-Year Only' is checked).",
    )

    class Meta:
        model = m.Building
        fields = ["name", "code", "description", "is_first_year_only", "is_active"]
        labels = {
            "name": "Building Name",
            "code": "Short Building Code (e.g. B1, B2)",
            "is_first_year_only": "1st-Year Only Block (Anti-Ragging Isolation)",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        if self.instance and self.instance.pk:
            self.fields["allowed_years_choices"].initial = [str(y) for y in self.instance.allowed_years_list]
        else:
            self.fields["allowed_years_choices"].initial = ["1", "2", "3", "4"]

    def clean(self):
        cd = super().clean()
        if cd.get("is_first_year_only"):
            cd["allowed_years"] = "1"
        else:
            yrs = cd.get("allowed_years_choices") or ["2", "3", "4"]
            cd["allowed_years"] = ",".join(sorted({str(y) for y in yrs}))
        return cd

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.allowed_years = self.cleaned_data["allowed_years"]
        if commit:
            obj.save()
        return obj


class StudentAddForm(BS, forms.Form):
    name = forms.CharField(max_length=100)
    roll_no = forms.CharField(max_length=30, label="Roll no. (also the login username)")
    course = forms.CharField(max_length=100, required=False)
    year_of_study = forms.TypedChoiceField(
        choices=m.Student.YEAR_CHOICES, coerce=int, initial=1, label="Academic year"
    )
    phone = forms.CharField(max_length=20, required=False)
    parent_name = forms.CharField(max_length=100, required=False)
    parent_phone = forms.CharField(max_length=20, required=False, label="Parent phone (parent's login is created from this)")
    preferred_room_type = forms.ChoiceField(
        choices=m.ROOM_PREF_CHOICES, required=False, initial="", label="Preferred room sharing type"
    )
    room = forms.ModelChoiceField(m.Room.objects.all(), required=False, empty_label="No room yet")

    def __init__(self, *a, **k):
        scoped_building = k.pop("building", None)
        super().__init__(*a, **k)
        qs = m.Room.objects.select_related("building").filter(
            pk__in=[r.pk for r in m.Room.objects.all() if r.vacancy > 0]
        )
        if scoped_building is not None:
            qs = qs.filter(building=scoped_building)
            if scoped_building.is_first_year_only:
                self.fields["year_of_study"].initial = 1
        cfg = m.FeeConfig.get_config()
        self.fields["room"].queryset = qs
        self.fields["room"].label_from_instance = (
            lambda r: f"{r} — {r.room_type_label} ({r.vacancy} free · ₹{cfg.get_rent_for_room(r):,.0f}/mo)"
        )

    def clean(self):
        cd = super().clean()
        room = cd.get("room")
        yr = cd.get("year_of_study") or 1
        if room and room.building_id and not room.building.allows_year(yr):
            year_lbl = dict(m.Student.YEAR_CHOICES).get(int(yr), f"Year {yr}")
            self.add_error(
                "room",
                f"Anti-ragging policy violation: {year_lbl} students cannot be placed in {room.building.name} "
                f"(restricted to {room.building.allowed_years_display}).",
            )
        return cd

    def save(self):
        d = self.cleaned_data
        try:
            return onboard_student(**d)
        except ValueError as e:
            raise forms.ValidationError(str(e))


class StudentEditForm(MF):
    class Meta:
        model = m.Student
        fields = ["course", "year_of_study", "preferred_room_type", "is_active"]
        labels = {"preferred_room_type": "Preferred Room Sharing Type"}

    def clean(self):
        cd = super().clean()
        yr = cd.get("year_of_study")
        if self.instance and self.instance.pk and yr is not None:
            cur_room = self.instance.room
            if cur_room and cur_room.building_id and not cur_room.building.allows_year(yr):
                year_lbl = dict(m.Student.YEAR_CHOICES).get(int(yr), f"Year {yr}")
                raise forms.ValidationError(
                    f"This student currently occupies {cur_room} ({cur_room.building.name}). "
                    f"Vacate their room before changing academic year to {year_lbl}."
                )
        return cd


class RoomForm(MF):
    class Meta:
        model = m.Room
        fields = ["building", "block", "number", "room_type", "capacity", "is_blacklisted", "blacklist_reason"]
        labels = {
            "building": "Hostel Building",
            "block": "Floor / Prefix (e.g. G for Ground, F for 1st)",
            "number": "Room number (e.g. 101, displays as B1 · G-101)",
            "room_type": "Room Sharing Type",
            "capacity": "Bed Capacity",
        }
        help_texts = {
            "building": "Select whether this room is in Building 1 (1st Year) or Building 2 (Senior Block).",
            "block": "Floor prefix indicates the floor: G = Ground Floor, F = First Floor, S = Second Floor, etc.",
            "number": "Enter room number (e.g. 101). If entered as G-101, the prefix is formatted automatically.",
            "room_type": "Choose 1 Sharing (1 bed), 2 Sharing (2 beds), or 3 Sharing (3 beds) for billing and assignment.",
        }

    def __init__(self, *a, **k):
        scoped_building = k.pop("building", None)
        super().__init__(*a, **k)
        qs = m.Building.objects.filter(is_active=True)
        if scoped_building is not None:
            qs = qs.filter(pk=scoped_building.pk)
            self.fields["building"].initial = scoped_building
        self.fields["building"].queryset = qs
        self.fields["building"].required = scoped_building is not None
        self.fields["room_type"].required = False
        self.fields["capacity"].required = False

    def clean(self):
        cd = super().clean()
        num = (cd.get("number") or "").strip()
        m_prefix = re.match(r"^([a-zA-Z]+)[ -](\d.*)$", num)
        if m_prefix:
            cd["block"] = m_prefix.group(1).upper()
            cd["number"] = m_prefix.group(2).strip()
            self.instance.block = cd["block"]
            self.instance.number = cd["number"]
        raw_rt = (self.data.get(self.add_prefix("room_type")) or "").strip() if hasattr(self, "data") and self.data else ""
        raw_cap = str(self.data.get(self.add_prefix("capacity")) or "").strip() if hasattr(self, "data") and self.data else ""
        rt = (cd.get("room_type") or "").strip()
        cap = cd.get("capacity")
        if raw_rt and not raw_cap:
            cap = m.ROOM_TYPE_CAPACITY.get(rt, 2)
        elif raw_cap and not raw_rt:
            rt = m.CAPACITY_TO_ROOM_TYPE.get(int(cap), "2_sharing")
        else:
            if not rt:
                rt = self.instance.room_type if self.instance and self.instance.pk else "2_sharing"
            if cap is None:
                cap = m.ROOM_TYPE_CAPACITY.get(rt, 2)
        if int(cap) < 1:
            self.add_error("capacity", "Capacity must be at least 1.")
        else:
            cd["room_type"] = rt
            cd["capacity"] = int(cap)
            self.instance.room_type = rt
            self.instance.capacity = int(cap)
        return cd


class AllocationForm(MF):
    class Meta:
        model = m.RoomAllocation
        fields = ["student", "room", "start_date"]

    def __init__(self, *a, **k):
        scoped_building = k.pop("building", None)
        room_type = k.pop("room_type", None)
        super().__init__(*a, **k)
        students_qs = m.Student.objects.filter(is_active=True).select_related("user")
        rooms_qs = m.Room.objects.filter(is_blacklisted=False).select_related("building")
        if scoped_building is not None:
            rooms_qs = rooms_qs.filter(building=scoped_building)
            allowed_yrs = scoped_building.allowed_years_list
            if scoped_building.is_first_year_only:
                students_qs = students_qs.filter(year_of_study=1)
            elif allowed_yrs:
                students_qs = students_qs.filter(year_of_study__in=allowed_yrs)
        if room_type in m.ROOM_TYPE_CAPACITY:
            rooms_qs = rooms_qs.filter(room_type=room_type)
        cfg = m.FeeConfig.get_config()
        self.fields["student"].queryset = students_qs
        self.fields["room"].queryset = rooms_qs
        self.fields["room"].label_from_instance = (
            lambda r: f"{r} — {r.room_type_label} ({r.vacancy} free · ₹{cfg.get_rent_for_room(r):,.0f}/mo)"
        )


class MenuForm(MF):
    class Meta:
        model = m.MealMenu
        fields = ["day", "meal", "items"]


class AnnouncementForm(MF):
    class Meta:
        model = m.Announcement
        fields = ["title", "body", "audience", "building"]

    def __init__(self, *a, **k):
        scoped_building = k.pop("building", None)
        super().__init__(*a, **k)
        if "building" in self.fields:
            qs = m.Building.objects.filter(is_active=True)
            if scoped_building is not None:
                qs = qs.filter(pk=scoped_building.pk)
                self.fields["building"].queryset = qs
                self.fields["building"].initial = scoped_building
                self.fields["building"].required = True
            else:
                self.fields["building"].queryset = qs
                self.fields["building"].required = False
                self.fields["building"].empty_label = "All Buildings"


class ComplaintStaffForm(MF):
    class Meta:
        model = m.Complaint
        fields = ["status", "staff_note"]


class ComplaintForm(MF):
    class Meta:
        model = m.Complaint
        fields = ["title", "description"]


class LeaveForm(MF):
    class Meta:
        model = m.LeaveRequest
        fields = ["from_date", "to_date", "reason"]


class FeeConfigForm(MF):
    class Meta:
        model = m.FeeConfig
        fields = [
            "rent_1_sharing",
            "rent_2_sharing",
            "rent_3_sharing",
            "rent_amount",
            "food_rate_per_day",
            "mess_cut_min_days",
            "mess_cut_rate_per_day",
            "mess_cut_mode",
            "count_leaves",
            "late_fine_amount",
            "late_fine_interval_days",
        ]
        labels = {
            "rent_1_sharing": "1 Sharing Monthly Rent (₹)",
            "rent_2_sharing": "2 Sharing Monthly Rent (₹)",
            "rent_3_sharing": "3 Sharing Monthly Rent (₹)",
            "rent_amount": "Fallback Room Rent — Unallocated (₹)",
            "food_rate_per_day": "Food Rate per Day (₹)",
            "mess_cut_min_days": "Consecutive Absent Days for Mess Cut",
            "mess_cut_rate_per_day": "Mess Cut Deduction Rate per Day (₹)",
            "mess_cut_mode": "Mess Cut Calculation Rule",
            "count_leaves": "Include Approved Leaves as Absence for Mess Cut",
            "late_fine_amount": "Late Fine Amount (₹)",
            "late_fine_interval_days": "Late Fine Overdue Interval (Days)",
        }
        help_texts = {
            "rent_1_sharing": "Monthly hostel rent per student assigned to a 1 Sharing (single) room.",
            "rent_2_sharing": "Monthly hostel rent per student assigned to a 2 Sharing (double) room.",
            "rent_3_sharing": "Monthly hostel rent per student assigned to a 3 Sharing (triple) room.",
            "rent_amount": "Fallback monthly rent applied only if a student is unallocated or in a custom-capacity room.",
            "food_rate_per_day": "Daily food / mess charge (e.g. ₹130).",
            "mess_cut_min_days": "Minimum consecutive absent days required to qualify for mess cut (default: 3 days).",
            "mess_cut_rate_per_day": "Amount to reduce per eligible day (default: ₹130 = daily food rate).",
            "late_fine_amount": "Fine charged for every overdue interval (e.g. ₹300).",
            "late_fine_interval_days": "Overdue days threshold interval (e.g. every 5 days: after 5 days past due -> +₹300, after 10 days -> +₹600).",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        for f_name in [
            "rent_1_sharing", "rent_2_sharing", "rent_3_sharing", "rent_amount",
            "late_fine_amount", "late_fine_interval_days", "count_leaves",
        ]:
            if f_name in self.fields:
                self.fields[f_name].required = False

    def clean(self):
        cd = super().clean()
        for f_name, fallback in (
            ("rent_1_sharing", getattr(self.instance, "rent_1_sharing", 3000)),
            ("rent_2_sharing", getattr(self.instance, "rent_2_sharing", 2000)),
            ("rent_3_sharing", getattr(self.instance, "rent_3_sharing", 1500)),
            ("rent_amount", getattr(self.instance, "rent_amount", 1500)),
        ):
            val = cd.get(f_name)
            if val is None:
                cd[f_name] = fallback
            elif val < 0:
                self.add_error(f_name, "Rent amount cannot be negative.")
        return cd


class FeeForm(MF):
    class Meta:
        model = m.Fee
        fields = ["student", "title", "rent_amount", "food_amount", "mess_cut_days", "mess_cut_amount", "fine_amount", "fine_waived", "amount", "due_date", "notes"]
        labels = {
            "rent_amount": "Room Rent (₹)",
            "food_amount": "Food Charges (₹)",
            "mess_cut_days": "Mess Cut Days",
            "mess_cut_amount": "Mess Cut Deduction (₹)",
            "fine_amount": "Late Fine (₹)",
            "fine_waived": "Waive Late Fine",
            "amount": "Total Net Payable (₹)",
            "notes": "Breakdown Notes / Remarks",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["student"].required = False
        self.fields["student"].empty_label = "All students currently staying"
        self.fields["student"].queryset = m.Student.objects.filter(is_active=True)
        if self.instance.pk:
            self.fields["student"].disabled = True
        for f_name in ["rent_amount", "food_amount", "mess_cut_days", "mess_cut_amount", "fine_amount", "fine_waived", "notes"]:
            if f_name in self.fields:
                self.fields[f_name].required = False

    def clean(self):
        cd = super().clean()
        rent = cd.get("rent_amount") or 0
        food = cd.get("food_amount") or 0
        mess_cut = cd.get("mess_cut_amount") or 0
        fine = cd.get("fine_amount") or 0
        waived = cd.get("fine_waived")
        if waived:
            fine = 0
            cd["fine_amount"] = 0
            self.instance.fine_amount = 0
        amt = cd.get("amount")
        if (rent or food) and (amt is None or amt == 0):
            base = max(0, rent + food - mess_cut)
            cd["base_amount"] = base
            cd["amount"] = base + fine
            self.instance.base_amount = base
            self.instance.amount = cd["amount"]
        elif amt is not None:
            if cd.get("base_amount") is None or cd.get("base_amount") == 0:
                cd["base_amount"] = max(0, amt - fine)
                self.instance.base_amount = cd["base_amount"]
        return cd


class PaymentForm(MF):
    class Meta:
        model = m.Payment
        fields = ["amount", "paid_on", "method", "reference"]
        labels = {
            "amount": "Amount Received (₹)",
            "paid_on": "Payment Date",
            "method": "Payment Method",
            "reference": "Transaction / UTR / Cheque Reference",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["reference"].widget.attrs["placeholder"] = "e.g. UPI-43219876, NEFT Ref, or Cheque No."


class WardenForm(BS, forms.Form):
    name = forms.CharField(max_length=100)
    username = forms.CharField(max_length=50)
    phone = forms.CharField(max_length=20, required=False)
    assigned_building = forms.ModelChoiceField(
        m.Building.objects.filter(is_active=True),
        required=False,
        empty_label="Head Warden (Full Access - All Buildings)",
        label="Warden Tier / Assigned Building",
        help_text="Select a building (e.g. First Year Block) to strictly lock this warden to it, or leave empty for Head Warden.",
    )

    def clean_username(self):
        u = self.cleaned_data["username"]
        if m.User.objects.filter(username=u).exists():
            raise forms.ValidationError("Username already taken.")
        return u


class ImportForm(BS, forms.Form):
    file = forms.FileField(label="CSV file")


class AllocationImportForm(BS, forms.Form):
    file = forms.FileField(label="CSV file", help_text="Upload a .csv file containing student roll numbers and allocated rooms.")


class RoomBulkAddForm(BS, forms.Form):
    MODE_CHOICES = [
        ("count", "Amount / Range"),
        ("floor", "Multi-Floor"),
        ("list", "Room List"),
        ("csv", "Upload CSV"),
    ]
    mode = forms.ChoiceField(choices=MODE_CHOICES, initial="count", required=False)
    building = forms.ModelChoiceField(
        m.Building.objects.filter(is_active=True),
        required=False,
        empty_label="Select building...",
        label="Hostel Building",
    )

    # Count / Range mode fields
    block = forms.CharField(max_length=20, initial="G", required=False, label="Floor / Prefix (G for Ground, F for 1st, S for 2nd)")
    count_block = forms.CharField(max_length=20, required=False)
    start_number = forms.CharField(max_length=20, initial="101", required=False, label="Starting room number (e.g. 101 -> G-101)")
    count = forms.IntegerField(min_value=1, initial=10, required=False, label="Number of rooms to add (amount)")
    end_number = forms.CharField(max_length=20, required=False, label="Or ending room number (optional)")
    room_type = forms.ChoiceField(choices=m.ROOM_TYPE_CHOICES, initial="2_sharing", required=False, label="Room sharing type")
    capacity = forms.IntegerField(min_value=1, initial=2, required=False, label="Capacity per room")
    count_capacity = forms.IntegerField(min_value=1, required=False)
    prefix = forms.CharField(max_length=10, required=False, widget=forms.HiddenInput)

    # Floor mode fields
    floor_block = forms.CharField(max_length=20, initial="G", required=False, label="Floor Prefix")
    start_floor = forms.IntegerField(min_value=0, initial=1, required=False, label="From floor")
    end_floor = forms.IntegerField(min_value=0, initial=3, required=False, label="To floor")
    rooms_per_floor = forms.IntegerField(min_value=1, initial=10, required=False, label="Rooms per floor")
    floor_room_type = forms.ChoiceField(choices=m.ROOM_TYPE_CHOICES, initial="2_sharing", required=False, label="Room sharing type")
    floor_capacity = forms.IntegerField(min_value=1, initial=2, required=False, label="Capacity per room")

    # List mode fields
    list_block = forms.CharField(max_length=20, initial="G", required=False, label="Default Floor Prefix")
    list_room_type = forms.ChoiceField(choices=m.ROOM_TYPE_CHOICES, initial="2_sharing", required=False, label="Room sharing type")
    list_capacity = forms.IntegerField(min_value=1, initial=2, required=False, label="Capacity per room")
    room_list = forms.CharField(widget=forms.Textarea(attrs={"rows": 4, "placeholder": "e.g. 101, 102, 103, 104\nor one per line"}),
                                required=False, label="Room numbers")

    # CSV mode fields
    file = forms.FileField(required=False, label="CSV file")


class WardenEditForm(MF):
    class Meta:
        model = m.User
        fields = ["first_name", "last_name", "phone", "assigned_building"]
        labels = {"assigned_building": "Warden Tier / Assigned Building"}

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        if "assigned_building" in self.fields:
            self.fields["assigned_building"].queryset = m.Building.objects.filter(is_active=True)
            self.fields["assigned_building"].required = False
            self.fields["assigned_building"].empty_label = "Head Warden (Full Access - All Buildings)"


class GatePassRequestForm(MF):
    class Meta:
        model = m.GatePass
        fields = ["pass_type", "out_at", "expected_return_at", "reason"]
        labels = {
            "pass_type": "Pass Type",
            "out_at": "Planned Departure (Date & Time)",
            "expected_return_at": "Expected Return / Curfew (Date & Time)",
            "reason": "Reason / Destination",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        if not self.is_bound and not (self.instance and self.instance.pk):
            now = timezone.localtime(timezone.now()).replace(second=0, microsecond=0)
            self.fields["out_at"].initial = (now + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M")
            self.fields["expected_return_at"].initial = (now + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M")

    def clean(self):
        cd = super().clean()
        out_at = cd.get("out_at")
        exp = cd.get("expected_return_at")
        if out_at and exp and exp <= out_at:
            self.add_error("expected_return_at", "Expected return date & time must be after departure time.")
        return cd


class VisitorLogForm(MF):
    class Meta:
        model = m.VisitorLog
        fields = ["student", "visitor_name", "relation", "phone", "purpose", "id_proof_last4"]
        labels = {
            "student": "Resident Being Visited",
            "visitor_name": "Visitor Full Name",
            "relation": "Relation to Resident",
            "phone": "Visitor Mobile / Phone",
            "purpose": "Purpose of Visit",
            "id_proof_last4": "ID Proof Reference (Last 4 Digits)",
        }

    def __init__(self, *a, **k):
        scoped_building = k.pop("building", None)
        super().__init__(*a, **k)
        qs = m.Student.objects.filter(is_active=True, is_suspended=False).select_related("user")
        if scoped_building is not None:
            allowed = scoped_building.allowed_years_list
            scoped_ids = [
                s.pk for s in qs
                if (s.room and s.room.building_id == scoped_building.pk)
                or (not s.room and (s.year_of_study == 1 if scoped_building.is_first_year_only else s.year_of_study in allowed))
            ]
            qs = qs.filter(pk__in=scoped_ids)
        self.fields["student"].queryset = qs
        self.fields["visitor_name"].widget.attrs["placeholder"] = "e.g. Rajesh Kumar"
        self.fields["relation"].widget.attrs["placeholder"] = "e.g. Father, Uncle, Friend"
        self.fields["phone"].widget.attrs["placeholder"] = "10-digit mobile number"
        self.fields["purpose"].widget.attrs["placeholder"] = "e.g. Family visit / Dropping luggage"
        self.fields["id_proof_last4"].widget.attrs["placeholder"] = "Last 4 digits of Aadhaar / PAN / DL"


class RoomTransferForm(BS, DateMixin, forms.Form):
    target_room = forms.ModelChoiceField(
        queryset=m.Room.objects.none(),
        empty_label="Choose compatible vacant room...",
        label="Target Room",
    )
    transfer_date = forms.DateField(initial=date.today, label="Transfer Effective Date")

    def __init__(self, *a, **k):
        student = k.pop("student", None)
        scoped_building = k.pop("building", None)
        super().__init__(*a, **k)

        qs = m.Room.objects.select_related("building").filter(is_blacklisted=False)
        if scoped_building is not None:
            qs = qs.filter(building=scoped_building)

        cur_room_id = student.room.pk if (student and student.room) else None
        cur_year = student.year_of_study if student else None

        compat_ids = []
        for r in qs:
            if cur_room_id and r.pk == cur_room_id:
                continue
            if r.vacancy <= 0:
                continue
            if cur_year is not None and r.building_id and not r.building.allows_year(cur_year):
                continue
            compat_ids.append(r.pk)

        cfg = m.FeeConfig.get_config()
        self.fields["target_room"].queryset = m.Room.objects.select_related("building").filter(pk__in=compat_ids)
        self.fields["target_room"].label_from_instance = (
            lambda r: f"Room {r} ({r.floor_display}) — {r.room_type_label} · {r.vacancy} free · ₹{cfg.get_rent_for_room(r):,.0f}/mo"
        )


class AcademicPromotionForm(BS, DateMixin, forms.Form):
    FROM_YEAR_CHOICES = [
        (1, "1st Year -> 2nd Year"),
        (2, "2nd Year -> 3rd Year"),
        (3, "3rd Year -> 4th Year"),
    ]

    from_year = forms.TypedChoiceField(
        choices=FROM_YEAR_CHOICES,
        coerce=int,
        initial=1,
        label="Graduating Cohort",
    )
    building = forms.ModelChoiceField(
        queryset=m.Building.objects.filter(is_active=True).order_by("code"),
        required=False,
        empty_label="All Active Buildings",
        label="Source Building Filter",
    )
    effective_date = forms.DateField(initial=date.today, label="Vacate / Transfer Date")
    auto_assign = forms.BooleanField(
        required=False,
        initial=True,
        label="Auto-assign vacant senior rooms matching each student's preferred sharing type",
    )
    allow_fallback = forms.BooleanField(
        required=False,
        initial=False,
        label="Fallback to another compatible tier if preferred sharing type is full",
    )


class RoomChangeRequestForm(MF):
    class Meta:
        model = m.RoomChangeRequest
        fields = ["requested_room_type", "reason"]
        labels = {
            "requested_room_type": "Target Room Sharing Tier",
            "reason": "Reason for Room Sharing Change",
        }

    def __init__(self, *a, **k):
        student = k.pop("student", None)
        super().__init__(*a, **k)

        cfg = m.FeeConfig.get_config()
        cur_room = student.room if student else None
        cur_rt = cur_room.room_type if cur_room else (student.preferred_room_type if student else "")
        cur_rent = cfg.get_rent_for_room(cur_room) if cur_room else cfg.get_rent_for_type(cur_rt)

        choices = []
        for rt_val, rt_lbl in m.ROOM_TYPE_CHOICES:
            if cur_room and cur_room.room_type == rt_val:
                continue
            tier_rent = cfg.get_rent_for_type(rt_val)
            diff = tier_rent - cur_rent
            if diff > 0:
                diff_txt = f"+₹{diff:,.0f}/mo"
            elif diff < 0:
                diff_txt = f"-₹{abs(diff):,.0f}/mo"
            else:
                diff_txt = "Same monthly rate"
            choices.append((rt_val, f"{rt_lbl} — ₹{tier_rent:,.0f}/mo ({diff_txt})"))

        self.fields["requested_room_type"].choices = choices
        self.fields["reason"].widget.attrs["placeholder"] = "e.g. Prefer single study space (1 Sharing) or budget 3 Sharing"


class SecurityDepositForm(BS, DateMixin, forms.Form):
    student = forms.ModelChoiceField(
        queryset=m.Student.objects.none(),
        label="Resident Student",
    )
    amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=1,
        initial="5000.00",
        label="Deposit Amount (₹)",
    )
    paid_on = forms.DateField(initial=date.today, label="Deposit Date")
    payment_method = forms.ChoiceField(
        choices=m.PAYMENT_METHOD_CHOICES,
        initial="Cash",
        label="Payment Mode",
    )
    reference = forms.CharField(
        max_length=60,
        required=False,
        label="Transaction / Receipt Ref",
    )

    def __init__(self, *a, **k):
        scoped_building = k.pop("building", None)
        super().__init__(*a, **k)
        qs = m.Student.objects.filter(is_active=True).select_related("user")
        if scoped_building is not None:
            allowed = scoped_building.allowed_years_list
            scoped_ids = [
                s.pk for s in qs
                if (s.room and s.room.building_id == scoped_building.pk)
                or (not s.room and (s.year_of_study == 1 if scoped_building.is_first_year_only else s.year_of_study in allowed))
            ]
            qs = qs.filter(pk__in=scoped_ids)
        self.fields["student"].queryset = qs
        self.fields["reference"].widget.attrs["placeholder"] = "Optional UPI / NEFT / Receipt ref"


class DepositDeductionForm(MF):
    class Meta:
        model = m.DepositDeduction
        fields = ["reason", "amount", "incurred_on"]
        labels = {
            "reason": "Deduction Reason (Damage / Key Loss)",
            "amount": "Deduction Amount (₹)",
            "incurred_on": "Date Incurred",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["reason"].widget.attrs["placeholder"] = "e.g. Key replacement / Room wall damage"


class DepositRefundForm(BS, DateMixin, forms.Form):
    refund_amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=0,
        label="Clearance Refund Amount (₹)",
    )
    refund_method = forms.ChoiceField(
        choices=m.PAYMENT_METHOD_CHOICES,
        initial="Bank Transfer",
        label="Refund Mode",
    )
    refund_reference = forms.CharField(
        max_length=60,
        required=False,
        label="UTR / Cheque / Voucher Ref",
    )
    refunded_on = forms.DateField(initial=date.today, label="Clearance Date")

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["refund_reference"].widget.attrs["placeholder"] = "Bank transfer UTR, Cheque no., or Cash voucher"
