from au_ledger.normalize import normalize_date, normalize_decimal, normalize_enum, normalize_header, normalize_phone


class TestPhone:
    def test_plain_10_digit(self):
        assert normalize_phone("9932302346") == "+919932302346"

    def test_with_country_code_no_plus(self):
        assert normalize_phone("919932302346") == "+919932302346"

    def test_with_plus_and_spaces(self):
        assert normalize_phone("+91 79328 96340") == "+917932896340"

    def test_leading_zero_11_digits(self):
        assert normalize_phone("08880395512") == "+918880395512"

    def test_dashed(self):
        assert normalize_phone("91-77187-50036") == "+917718750036"

    def test_parens_plus(self):
        assert normalize_phone("(+91) 9932302346") == "+919932302346"

    def test_too_short_is_invalid(self):
        assert normalize_phone("123456789") is None  # 9 digits

    def test_bad_prefix_is_invalid(self):
        assert normalize_phone("5123456789") is None  # starts with 5

    def test_landline_is_invalid(self):
        assert normalize_phone("022-2500-1234") is None

    def test_non_numeric_is_invalid(self):
        assert normalize_phone("N/A") is None

    def test_foreign_number_is_invalid(self):
        assert normalize_phone("+1 415 555 0134") is None


class TestDate:
    def test_iso(self):
        assert normalize_date("2026-11-23").isoformat() == "2026-11-23"

    def test_slash_day_first(self):
        assert normalize_date("27/10/2026").isoformat() == "2026-10-27"

    def test_dash_day_first(self):
        assert normalize_date("11-12-2026").isoformat() == "2026-12-11"

    def test_month_name(self):
        assert normalize_date("01-Dec-2026").isoformat() == "2026-12-01"

    def test_month_name_case_insensitive(self):
        assert normalize_date("01-dec-2026").isoformat() == "2026-12-01"

    def test_impossible_date_31_feb(self):
        assert normalize_date("31/02/2026") is None

    def test_impossible_month_13(self):
        assert normalize_date("2026-13-01") is None

    def test_garbage(self):
        assert normalize_date("soon") is None
        assert normalize_date("TBD") is None


class TestDecimal:
    def test_plain(self):
        assert str(normalize_decimal("6850")) == "6850.00"

    def test_rupee_symbol_with_commas(self):
        assert str(normalize_decimal("₹27,554")) == "27554.00"

    def test_rs_dot(self):
        assert str(normalize_decimal("Rs. 25301")) == "25301.00"

    def test_inr_prefix_decimal(self):
        assert str(normalize_decimal("INR 25301.4")) == "25301.40"

    def test_negative_is_invalid(self):
        assert normalize_decimal("-100") is None

    def test_garbage(self):
        assert normalize_decimal("twelve thousand") is None
        assert normalize_decimal("N/A") is None


class TestEnum:
    def test_exact(self):
        assert normalize_enum("en", ["en", "hi"]) == "en"

    def test_case_insensitive(self):
        assert normalize_enum("EN", ["en", "hi"]) == "en"

    def test_padded(self):
        assert normalize_enum(" hi ", ["en", "hi"]) == "hi"

    def test_not_in_values(self):
        assert normalize_enum("english", ["en", "hi"]) is None


class TestHeader:
    def test_lower_trim_collapse(self):
        assert normalize_header("  Mobile_No  ") == "mobile no"

    def test_multi_underscore(self):
        assert normalize_header("Policy___Number") == "policy number"

    def test_already_clean(self):
        assert normalize_header("phone") == "phone"
