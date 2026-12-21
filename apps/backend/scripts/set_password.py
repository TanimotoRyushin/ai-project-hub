"""Set a password for a pre-registered Sheets account from an administrator terminal."""
import argparse
import warnings
from getpass import GetPassWarning, getpass
from uuid import UUID

from pydantic import SecretStr, ValidationError

from hub.config import Config
from hub.main import system_book, verify_system_book
from hub.models import StorageUnavailable
from hub.password import PasswordReset
from hub.sheets_auth import CredentialStore


def prompt_password() -> SecretStr:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        password = SecretStr(getpass("新しいパスワード（15文字以上） "))
        if password != SecretStr(getpass("パスワードを再入力 ")):
            raise ValueError("パスワードが一致しません")
    return password


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", type=UUID, required=True)
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    try:
        username = PasswordReset(username=args.username).username
        config = Config.from_env()
        if config.mode != "google" or config.auth_provider != "sheets":
            raise ValueError("Set APP_MODE=google and AUTH_PROVIDER=sheets")
        book = system_book(config)
        verify_system_book(book, config)
        if "PasswordCredentials" not in book.tabs():
            raise ValueError("Run scripts.initialize_system first")
        password = prompt_password()
        CredentialStore(book).set_password(args.user_id, username, password)
    except (GetPassWarning, EOFError):
        parser.exit(1, "Use an interactive terminal with hidden input.\n")
    except ValidationError:
        parser.exit(1, "Invalid username.\n")
    except StorageUnavailable:
        parser.exit(1, "Could not confirm the change. Check the system book and retry.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print("Password set.")


if __name__ == "__main__":
    main()
