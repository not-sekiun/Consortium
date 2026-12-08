import pytest

from consortium.framework.options.validating_functions import (
    validate_is_cidr,
    validate_is_datetime,
    validate_is_directory_and_exists,
    validate_is_file_and_exists,
    validate_is_filesystem_path_and_exists,
    validate_is_http_url,
    validate_is_ip_address,
    validate_is_url,
    validate_is_url_path,
    validate_is_uuid4,
)
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError,
)

_CASES = [
    (validate_is_datetime, "2026-12-08T10:30:00+00:00", "08/12/2026"),
    (validate_is_datetime, "2026-12-08", "not a date"),
    (validate_is_uuid4, "2b8f6f3e-1c55-4d8e-9a2f-6a1c2b3d4e5f", "not-a-uuid"),
    # A valid UUID4 without hyphens is rejected: the hyphenated form is required.
    (
        validate_is_uuid4,
        "2b8f6f3e-1c55-4d8e-9a2f-6a1c2b3d4e5f",
        "2b8f6f3e1c554d8e9a2f6a1c2b3d4e5f",
    ),
    (validate_is_ip_address, "192.168.1.10", "192.168.1.256"),
    (validate_is_ip_address, "::1", "localhost"),
    (validate_is_cidr, "10.0.0.0/8", "10.0.0.1/8"),  # host bits set
    (validate_is_cidr, "fd00::/8", "10.0.0.0/33"),
    (validate_is_url, "ftp://files.example.com/a", "example.com/path"),
    (validate_is_url, "https://example.com", "https://"),
    (validate_is_http_url, "http://example.com:8080/x", "ftp://example.com"),
    (validate_is_http_url, "https://example.com", "https:///no-host"),
    (validate_is_url_path, "/api/v1/check-in", "api/v1"),  # must start with /
    (validate_is_url_path, "/a/b", "/a?x=1"),  # no query string
    (validate_is_url_path, "/a/b", "/a#frag"),  # no fragment
    (validate_is_url_path, "/%41/b", "/a b"),  # illegal character
    (validate_is_url_path, "/a/b", "//example.com/a"),  # network location
]


@pytest.mark.parametrize(("validator", "valid", "_invalid"), _CASES)
def test_validating_function_accepts_valid_value(validator, valid, _invalid):
    assert validator(valid) is None


@pytest.mark.parametrize(("validator", "_valid", "invalid"), _CASES)
def test_validating_function_rejects_invalid_value(validator, _valid, invalid):
    with pytest.raises(OptionValueValidationError):
        validator(invalid)


def test_filesystem_validators_distinguish_files_directories_and_missing_paths(
    tmp_path,
):
    file_path = tmp_path / "file.txt"
    file_path.write_text("x")
    missing = tmp_path / "missing"

    validate_is_filesystem_path_and_exists(str(file_path))
    validate_is_filesystem_path_and_exists(str(tmp_path))
    validate_is_file_and_exists(str(file_path))
    validate_is_directory_and_exists(str(tmp_path))

    for validator, path in [
        (validate_is_filesystem_path_and_exists, missing),
        (validate_is_file_and_exists, tmp_path),
        (validate_is_file_and_exists, missing),
        (validate_is_directory_and_exists, file_path),
        (validate_is_directory_and_exists, missing),
    ]:
        with pytest.raises(OptionValueValidationError):
            validator(str(path))
