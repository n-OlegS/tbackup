from pathlib import Path
from getpass import getpass
import os
import re
import time
import json
import sqlite3
import asyncio
import warnings
import csv
import hashlib
import datetime
import logging
from dotenv import load_dotenv
from telethon import TelegramClient, events, errors

# Enable verbose logging for Telethon
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.DEBUG
)
logger = logging.getLogger(__name__)
from telethon.tl.types import User, Channel, Chat, ChannelForbidden, MessageMediaWebPage
from jinja2 import Environment, FileSystemLoader
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
from telethon.tl.functions.contacts import GetContactsRequest
from telethon.tl.functions.auth import SendCodeRequest, SignInRequest
from telethon.tl.types import CodeSettings

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

# Load environment variables from .env file
load_dotenv()

api_id = int(os.getenv('TELEGRAM_API_ID', 0))
api_hash = os.getenv('TELEGRAM_API_HASH', '')

# SOCKS5 proxy configuration
proxy = {
            'proxy_type': 'socks5',
                'addr': os.getenv('SOCKS5_HOST', '127.0.0.1'),
                    'port': int(os.getenv('SOCKS5_PORT', '1080')),
                        'rdns': True
                        }

# Get API credentials from environment variables
api_id = int(os.getenv('TELEGRAM_API_ID', 0))
api_hash = os.getenv('TELEGRAM_API_HASH', '')

# Get output folder from environment variables
output_folder = os.getenv('OUTPUT_FOLDER', 'telegram_backups')

# Check if output folder is on network storage and use local temp if needed
use_local_temp = os.getenv('USE_LOCAL_TEMP', 'false').lower() == 'true'
local_temp_folder = os.getenv('LOCAL_TEMP_FOLDER', '/tmp/telegram_backups')

# Checkpoint interval for periodic backups (default: 1000 messages)
checkpoint_interval = int(os.getenv('CHECKPOINT_INTERVAL', '1000'))

# Validate API credentials
if not api_id or not api_hash:
    print("Error: TELEGRAM_API_ID and TELEGRAM_API_HASH must be set in your .env file")
    print("Get your credentials from https://my.telegram.org")
    print("Create a .env file with:")
    print("TELEGRAM_API_ID=your_api_id")
    print("TELEGRAM_API_HASH=your_api_hash")
    print("OUTPUT_FOLDER=telegram_backups")
    print("CHECKPOINT_INTERVAL=1000  # Optional: messages between checkpoints")
    exit(1)

# Create output folder if it doesn't exist
os.makedirs(output_folder, exist_ok=True)

def get_url_from_forwarded(forwarded):
    if forwarded is None:
        return None
    match = re.search(r"channel_id=(\d+).*channel_post=(\d+)", forwarded)
    if match:
        channel_id, channel_post = match.groups()
        return f"https://t.me/c/{channel_id}/{channel_post}"
    return None

def sanitize_filename(filename):
    return re.sub(r'[^\w\-_\. ]', '_', filename)

def get_file_hash(file_path):
    if not os.path.exists(file_path):
        return None
    
    hash_md5 = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()

async def get_db_connection(db_name, max_retries=5):
    """Get a database connection with proper configuration and retry logic."""
    # Try to clean up any orphaned connections first
    try:
        # Force unlock by opening and immediately closing
        temp_conn = sqlite3.connect(db_name, timeout=1.0)
        temp_conn.close()
    except:
        pass
    
    for attempt in range(max_retries):
        try:
            # First, try to remove WAL files if they exist and are causing issues
            if attempt > 1:
                wal_file = db_name + "-wal"
                shm_file = db_name + "-shm"
                try:
                    if os.path.exists(wal_file):
                        print(f"Removing WAL file: {wal_file}")
                        os.remove(wal_file)
                    if os.path.exists(shm_file):
                        print(f"Removing SHM file: {shm_file}")
                        os.remove(shm_file)
                except:
                    pass
            
            conn = sqlite3.connect(db_name, timeout=60.0)
            
            # NAS-optimized SQLite settings
            conn.execute("PRAGMA journal_mode=DELETE")  # Better for network storage
            conn.execute("PRAGMA synchronous=OFF")  # Reduce network I/O (trade safety for speed)
            conn.execute("PRAGMA temp_store=MEMORY")  # Keep temp data in RAM
            conn.execute("PRAGMA busy_timeout=120000")  # 2 minute timeout for network latency
            conn.execute("PRAGMA locking_mode=NORMAL")  # Normal locking mode
            conn.execute("PRAGMA cache_size=-64000")  # 64MB cache to reduce network calls
            conn.execute("PRAGMA page_size=4096")  # Larger pages for network efficiency
            
            # Test the connection
            conn.execute("SELECT 1").fetchone()
            
            return conn
            
        except sqlite3.OperationalError as e:
            if "database is locked" in str(e).lower() and attempt < max_retries - 1:
                wait_time = 10 * (attempt + 1)
                print(f"Database is locked (attempt {attempt + 1}/{max_retries}). Waiting {wait_time} seconds...")
                await asyncio.sleep(wait_time)
                continue
            else:
                raise
    
    # This should never be reached, but just in case
    raise sqlite3.OperationalError("Failed to connect to database after multiple attempts")

def get_db_connection_sync(db_name, max_retries=5):
    """Get a database connection with proper configuration and retry logic (synchronous version)."""
    import time
    
    # Try to clean up any orphaned connections first
    try:
        # Force unlock by opening and immediately closing
        temp_conn = sqlite3.connect(db_name, timeout=1.0)
        temp_conn.close()
    except:
        pass
    
    for attempt in range(max_retries):
        try:
            # First, try to remove WAL files if they exist and are causing issues
            if attempt > 1:
                wal_file = db_name + "-wal"
                shm_file = db_name + "-shm"
                try:
                    if os.path.exists(wal_file):
                        print(f"Removing WAL file: {wal_file}")
                        os.remove(wal_file)
                    if os.path.exists(shm_file):
                        print(f"Removing SHM file: {shm_file}")
                        os.remove(shm_file)
                except:
                    pass
            
            conn = sqlite3.connect(db_name, timeout=60.0)
            
            # NAS-optimized SQLite settings
            conn.execute("PRAGMA journal_mode=DELETE")  # Better for network storage
            conn.execute("PRAGMA synchronous=OFF")  # Reduce network I/O (trade safety for speed)
            conn.execute("PRAGMA temp_store=MEMORY")  # Keep temp data in RAM
            conn.execute("PRAGMA busy_timeout=120000")  # 2 minute timeout for network latency
            conn.execute("PRAGMA locking_mode=NORMAL")  # Normal locking mode
            conn.execute("PRAGMA cache_size=-64000")  # 64MB cache to reduce network calls
            conn.execute("PRAGMA page_size=4096")  # Larger pages for network efficiency
            
            # Test the connection
            conn.execute("SELECT 1").fetchone()
            
            return conn
            
        except sqlite3.OperationalError as e:
            if "database is locked" in str(e).lower() and attempt < max_retries - 1:
                wait_time = 10 * (attempt + 1)
                print(f"Database is locked (attempt {attempt + 1}/{max_retries}). Waiting {wait_time} seconds...")
                time.sleep(wait_time)
                continue
            else:
                raise
    
    # This should never be reached, but just in case
    raise sqlite3.OperationalError("Failed to connect to database after multiple attempts")

def cleanup_database_files(db_name):
    """Clean up SQLite auxiliary files that might be causing locks."""
    files_to_clean = [
        db_name + "-wal",
        db_name + "-shm",
        db_name + "-journal"
    ]
    
    for file_path in files_to_clean:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
                print(f"Cleaned up: {file_path}")
            except Exception as e:
                print(f"Could not remove {file_path}: {e}")

async def execute_with_retry(cursor, query, params=None, max_retries=3):
    """Execute a database query with retry logic for locked databases."""
    for attempt in range(max_retries):
        try:
            if params:
                return cursor.execute(query, params)
            else:
                return cursor.execute(query)
        except sqlite3.OperationalError as e:
            if "database is locked" in str(e).lower() and attempt < max_retries - 1:
                wait_time = 5 * (attempt + 1)
                print(f"Database locked during query execution (attempt {attempt + 1}/{max_retries}). Waiting {wait_time} seconds...")
                await asyncio.sleep(wait_time)
                continue
            else:
                raise

def execute_with_retry_sync(cursor, query, params=None, max_retries=3):
    """Execute a database query with retry logic for locked databases (synchronous version)."""
    import time
    for attempt in range(max_retries):
        try:
            if params:
                return cursor.execute(query, params)
            else:
                return cursor.execute(query)
        except sqlite3.OperationalError as e:
            if "database is locked" in str(e).lower() and attempt < max_retries - 1:
                wait_time = 5 * (attempt + 1)
                print(f"Database locked during query execution (attempt {attempt + 1}/{max_retries}). Waiting {wait_time} seconds...")
                time.sleep(wait_time)
                continue
            else:
                raise

class DatabaseRetryContext:
    """Context manager for database operations with retry logic."""
    def __init__(self, conn, cursor, max_retries=3):
        self.conn = conn
        self.cursor = cursor
        self.max_retries = max_retries
        self.operations = []
    
    async def execute(self, query, params=None):
        """Queue a database operation to be executed."""
        self.operations.append((query, params))
    
    async def __aenter__(self):
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Execute all queued operations with retry logic."""
        for attempt in range(self.max_retries):
            try:
                for query, params in self.operations:
                    if params:
                        self.cursor.execute(query, params)
                    else:
                        self.cursor.execute(query)
                self.conn.commit()
                break
            except sqlite3.OperationalError as e:
                if "database is locked" in str(e).lower() and attempt < self.max_retries - 1:
                    wait_time = 5 * (attempt + 1)
                    print(f"Database locked during batch execution (attempt {attempt + 1}/{self.max_retries}). Waiting {wait_time} seconds...")
                    await asyncio.sleep(wait_time)
                    continue
                else:
                    raise
        return False

def get_working_db_path(final_db_path):
    """Get the working database path - either local temp or final location."""
    if use_local_temp:
        # Create local temp directory if it doesn't exist
        os.makedirs(local_temp_folder, exist_ok=True)
        # Use the same filename but in local temp folder
        filename = os.path.basename(final_db_path)
        return os.path.join(local_temp_folder, filename)
    else:
        return final_db_path

def copy_to_final_location(temp_db_path, final_db_path):
    """Copy database from temp location to final location."""
    if use_local_temp and temp_db_path != final_db_path:
        import shutil
        print(f"Copying database from {temp_db_path} to {final_db_path}...")
        # Ensure final directory exists
        os.makedirs(os.path.dirname(final_db_path), exist_ok=True)
        shutil.copy2(temp_db_path, final_db_path)
        # Clean up temp file
        try:
            os.remove(temp_db_path)
        except:
            pass
        print("Database copied successfully.")

def checkpoint_progress(temp_db_path, final_db_path, message_count):
    """Create a checkpoint by copying temp database to final location."""
    if use_local_temp and temp_db_path != final_db_path:
        import shutil
        try:
            checkpoint_time = datetime.datetime.now().strftime("%H:%M:%S")
            print(f"\n[{checkpoint_time}] Checkpoint: Saving progress after {message_count} messages...")
            # Ensure final directory exists
            os.makedirs(os.path.dirname(final_db_path), exist_ok=True)
            # Copy but don't remove temp file (we're still working)
            shutil.copy2(temp_db_path, final_db_path)
            print(f"[{checkpoint_time}] ✓ Checkpoint saved. Progress preserved up to message {message_count}.")
        except Exception as e:
            print(f"\n[{checkpoint_time}] ✗ Checkpoint failed: {e}")
            print("Continuing without checkpoint...")
    else:
        # If not using temp, still log the checkpoint for user awareness
        checkpoint_time = datetime.datetime.now().strftime("%H:%M:%S")
        print(f"\n[{checkpoint_time}] ✓ Progress checkpoint: {message_count} messages processed.")

def extract_user_id(from_id_str):
    if not from_id_str:
        return None
    
    match = re.search(r"user_id=(\d+)", from_id_str)
    if match:
        return match.group(1)
    
    match = re.search(r"channel_id=(\d+)", from_id_str)
    if match:
        return match.group(1)
    
    match = re.search(r"chat_id=(\d+)", from_id_str)
    if match:
        return match.group(1)
    
    if from_id_str.isdigit():
        return from_id_str
    
    return None

async def get_contacts(client, phone_number):
    print("Extracting contacts list...")
    
    contacts_filename = os.path.join(output_folder, f"contacts_{phone_number}.csv")
    
    try:
        result = await client(GetContactsRequest(hash=0))
        contacts = result.contacts
        users = {user.id: user for user in result.users}

        with open(contacts_filename, "w", encoding="utf-8-sig", newline='') as csvfile:
            csv_writer = csv.writer(csvfile)
            
            csv_writer.writerow(["Index", "Name", "Phone", "Username", "ID"])
            
            for i, contact in enumerate(contacts):
                user = users.get(contact.user_id, None)
                
                if isinstance(user, User):
                    name_parts = []
                    if user.first_name:
                        name_parts.append(user.first_name)
                    if user.last_name:
                        name_parts.append(user.last_name)
                    name = " ".join(name_parts) if name_parts else "No name"
                    
                    phone = user.phone or "Private"
                    username = f"@{user.username}" if user.username else "No username"
                    user_id = user.id
                else:
                    name = "Deleted user"
                    phone = "Not available"
                    username = "Not available"
                    user_id = contact.user_id

                csv_writer.writerow([i, name, phone, username, user_id])
                
                contact_info = (
                    f"{i}: {name} | "
                    f"Phone: {phone} | "
                    f"Username: {username} | "
                    f"ID: {user_id}"
                )
                print(contact_info)

        print(f"\n{len(contacts)} contacts extracted. List saved in '{contacts_filename}'")
        return contacts

    except Exception as e:
        print(f"Error getting contacts: {str(e)}")
        return []

async def main():
    phone_number = input("Enter your phone number: ")
    client = TelegramClient(
        phone_number,
        api_id,
        api_hash,
        receive_updates=False,
        proxy=proxy
    )

    await client.connect()
    print(f"Connected to DC: {client.session.dc_id}")

    if not await client.is_user_authorized():
        print(f"Sending code request to {phone_number}...")
        try:
            result = await client(SendCodeRequest(phone_number, api_id, api_hash, CodeSettings()))
            print(f"SendCodeRequest result: {result}")
            print(f"Code type: {result.type}")
            phone_code_hash = result.phone_code_hash

            code = input("Enter the code you received: ")

            try:
                await client(SignInRequest(phone_number, phone_code_hash, code))
            except errors.SessionPasswordNeededError:
                from getpass import getpass
                password = getpass("Enter your Telegram 2FA password: ")
                await client.sign_in(password=password)

        except Exception as e:
            print(f"Auth error: {type(e).__name__}: {e}")
            raise

    me = await client.get_me()
    print(f"Session started as {me.first_name}")
    
    await delete_telegram_service_messages(client)
    
    await get_contacts(client, phone_number)

    entities = {
        "Users": [],
        "Channels": [],
        "Supergroups": [],
        "Groups": [],
        "Unknown": []
    }

    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        if isinstance(entity, User):
            entity_type = "Users"
            name = entity.first_name
        elif isinstance(entity, Channel):
            entity_type = "Channels" if entity.broadcast else "Supergroups"
            name = entity.title
        elif isinstance(entity, Chat):
            entity_type = "Groups"
            name = entity.title
        elif isinstance(entity, ChannelForbidden):
            entity_type = "Unknown"
            name = f"ID: {entity.id}"
        else:
            entity_type = "Unknown"
            name = f"ID: {entity.id}"
        
        entities[entity_type].append((entity.id, name, entity))

    entities_filename = os.path.join(output_folder, f"entities_{phone_number}.csv")
    
    with open(entities_filename, "w", encoding="utf-8-sig", newline='') as csvfile:
        csv_writer = csv.writer(csvfile)
        
        csv_writer.writerow(["Index", "Type", "Name", "ID"])
        
        index = 0
        for category, entity_list in entities.items():
            print(f"\n{category}:")
            
            for id, name, _ in entity_list:
                csv_writer.writerow([index, category, name, id])
                
                line = f"{index}: {name} (ID: {id})"
                if category == "Unknown":
                    print(f"\033[1m{line}\033[0m")  
                else:
                    print(line)
                index += 1

    print(f"\nThe entity list has been saved in '{entities_filename}'")

    while True:
        choice = input("\nWhat would you like to do?\n[E] Process specific entity\n[T] Process all entities\n[U] Update existing backup\n[D] Delete Telegram service messages\n[X] Close current session\n[S] Exit\nOption: ").lower()
        
        if choice == 'e':
            selected_index = int(input("Enter the number corresponding to the entity you want to process: "))
            flat_entities = [entity for category in entities.values() for entity in category]
            limit = input("How many messages do you want to retrieve? (Press Enter for all): ")
            limit = int(limit) if limit.isdigit() else None
            download_media = input("Do you want to download media files? (Y/N): ").lower() == 'y'
            await process_entity(client, *flat_entities[selected_index], limit=limit, download_media=download_media)
        elif choice == 't':
            limit = input("How many messages do you want to retrieve per entity? (Press Enter for all): ")
            limit = int(limit) if limit.isdigit() else None
            download_media = input("Do you want to download media files? (Y/N): ").lower() == 'y'
            
            for category in entities.values():
                for entity in category:
                    await process_entity(client, *entity, limit=limit, download_media=download_media)
        elif choice == 'u':
            selected_index = int(input("Enter the number corresponding to the entity you want to update: "))
            flat_entities = [entity for category in entities.values() for entity in category]
            download_media = input("Do you want to download media files? (Y/N): ").lower() == 'y'
            await update_entity(client, *flat_entities[selected_index], download_media=download_media)
        elif choice == 'd':
            await delete_telegram_service_messages(client)
        elif choice == 'x':
            session_closed = await close_current_session(client)
            if session_closed:
                print("Program terminated due to session closure.")
                return
        elif choice == 's':
            print("\nAutomatically closing session before exiting...")
            await close_current_session(client)
            break

        if choice != 's':
            continue_processing = input("\nDo you want to perform another operation? (Y/N): ").lower()
            if continue_processing != 'y':
                print("\nAutomatically closing session before exiting...")
                await close_current_session(client)
                break

    print("Program terminated. Thank you for using the Telegram extractor!")
    
    if client.is_connected():
        print("Closing session before exiting...")
        await close_current_session(client)

async def select_account():
    session_dir = Path(__file__).resolve().parent

    while True:
        sessions = sorted(session_dir.glob("*.session"))

        print("\n" + "=" * 50)
        print("TELEGRAM BACKUP - ACCOUNT MANAGER")
        print("=" * 50)

        if sessions:
            print("\nSaved sessions:")
            for i, session in enumerate(sessions, 1):
                print(f"[{i}] {session.stem}")
        else:
            print("\nNo saved sessions found.")

        print("\n[A] Add new account")
        print("[Q] Quit")

        choice = input("\nSelect account: ").strip().lower()

        if choice == "q":
            return None, None

        if choice == "a":
            phone = input(
                "Enter phone number with country code: "
            ).strip()

            phone = re.sub(r"[\s()-]", "", phone)

            if not re.fullmatch(r"\+?\d{5,15}", phone):
                print("Invalid phone number.")
                continue

            phone = "+" + phone.lstrip("+")
            session_path = session_dir / f"{phone}.session"

            # Reuse an existing session without a leading +
            alternative = session_dir / f"{phone[1:]}.session"

            if not session_path.exists() and alternative.exists():
                session_path = alternative

            return session_path, phone

        if choice.isdigit():
            index = int(choice) - 1

            if 0 <= index < len(sessions):
                return sessions[index], None

        print("Invalid selection.")


async def account_menu(client, phone_number):
    await get_contacts(client, phone_number)

    entities = {
        "Users": [],
        "Channels": [],
        "Supergroups": [],
        "Groups": [],
        "Unknown": []
    }

    async for dialog in client.iter_dialogs():
        entity = dialog.entity

        if isinstance(entity, User):
            entity_type = "Users"
            name = entity.first_name or "Unknown user"

        elif isinstance(entity, Channel):
            entity_type = (
                "Channels" if entity.broadcast else "Supergroups"
            )
            name = entity.title

        elif isinstance(entity, Chat):
            entity_type = "Groups"
            name = entity.title

        else:
            entity_type = "Unknown"
            name = f"ID: {entity.id}"

        entities[entity_type].append(
            (entity.id, name, entity)
        )

    entities_filename = os.path.join(
        output_folder,
        f"entities_{phone_number}.csv"
    )

    flat_entities = []

    with open(
        entities_filename,
        "w",
        encoding="utf-8-sig",
        newline=""
    ) as csvfile:

        writer = csv.writer(csvfile)
        writer.writerow(["Index", "Type", "Name", "ID"])

        index = 0

        for category, entity_list in entities.items():
            print(f"\n{category}:")

            for entity_id, name, entity in entity_list:
                writer.writerow(
                    [index, category, name, entity_id]
                )

                print(f"{index}: {name} (ID: {entity_id})")

                flat_entities.append(
                    (entity_id, name, entity)
                )

                index += 1

    print(f"\nEntity list saved: {entities_filename}")

    while True:
        print("\n" + "=" * 50)
        print(f"CURRENT ACCOUNT: {phone_number}")
        print("=" * 50)

        print("[E] Process specific entity")
        print("[T] Process all entities")
        print("[U] Update existing backup")
        print("[S] Switch account (keep session)")
        print("[X] Log out and revoke session")
        print("[Q] Quit (keep session)")

        choice = input("\nOption: ").strip().lower()

        if choice in ("e", "u"):
            selected = input("Enter entity index: ").strip()

            if not selected.isdigit():
                print("Invalid entity index.")
                continue

            index = int(selected)

            if not 0 <= index < len(flat_entities):
                print("Entity index out of range.")
                continue

            selected_entity = flat_entities[index]

        if choice == "e":
            limit = input(
                "Number of messages (Enter for all): "
            ).strip()

            limit = int(limit) if limit.isdigit() else None

            download_media = input(
                "Download media? (Y/N): "
            ).lower() == "y"

            await process_entity(
                client,
                *selected_entity,
                limit=limit,
                download_media=download_media
            )

        elif choice == "t":
            limit = input(
                "Messages per entity (Enter for all): "
            ).strip()

            limit = int(limit) if limit.isdigit() else None

            download_media = input(
                "Download media? (Y/N): "
            ).lower() == "y"

            for entity in flat_entities:
                await process_entity(
                    client,
                    *entity,
                    limit=limit,
                    download_media=download_media
                )

        elif choice == "u":
            download_media = input(
                "Download media? (Y/N): "
            ).lower() == "y"

            await update_entity(
                client,
                *selected_entity,
                download_media=download_media
            )

        elif choice == "s":
            print("Switching account. Session preserved.")
            return "switch"

        elif choice == "x":
            confirm = input(
                "Revoke this session? You will need to "
                "log in again. (Y/N): "
            ).strip().lower()

            if confirm == "y":
                if await client.log_out():
                    print("Session revoked.")
                    return "switch"

                print("Logout failed.")

        elif choice == "q":
            return "quit"

        else:
            print("Invalid option.")


async def main():
    global output_folder
    global local_temp_folder

    # Restrict permissions on newly created files.
    os.umask(0o077)

    base_output_folder = Path(output_folder).resolve()
    base_temp_folder = Path(local_temp_folder).resolve()

    while True:
        session_path, phone_number = await select_account()

        if session_path is None:
            break

        client = None

        try:
            client = TelegramClient(
                str(session_path),
                api_id,
                api_hash,
                receive_updates=False,
                proxy=proxy
            )

            os.chmod(session_path, 0o600)

            print(f"\nOpening session: {session_path.name}")

            await client.connect()

            if not await client.is_user_authorized():
                print("Authentication required.")

                if phone_number is None:
                    phone_number = input(
                        "Enter your phone number: "
                    ).strip()

                await client.start(
                    phone=phone_number,
                    code_callback=lambda: input(
                        "Enter Telegram login code: "
                    ).strip(),
                    password=lambda: getpass(
                        "Enter Telegram 2FA password: "
                    )
                )

            else:
                print("Existing authorized session restored.")

            me = await client.get_me()

            if me is None:
                raise RuntimeError("Could not retrieve account.")

            phone_number = (
                f"+{me.phone}" if me.phone else session_path.stem
            )

            print(f"\nLogged in as: {me.first_name}")
            print(f"Account ID: {me.id}")
            print(f"Connected to DC: {client.session.dc_id}")

            # Separate backups for each Telegram account.
            output_folder = str(
                base_output_folder / f"account_{me.id}"
            )

            local_temp_folder = str(
                base_temp_folder / f"account_{me.id}"
            )

            os.makedirs(output_folder, exist_ok=True)

            print(f"Backup directory: {output_folder}")

            result = await account_menu(
                client,
                phone_number
            )

            if result == "quit":
                break

        except Exception as e:
            logger.exception("Account operation failed")
            print(f"\nError: {type(e).__name__}: {e}")

        finally:
            if client is not None:
                await client.disconnect()

            output_folder = str(base_output_folder)
            local_temp_folder = str(base_temp_folder)

    print("\nProgram terminated.")
    print("Authorized sessions have been preserved.")

async def media_exists(cursor, entity_id, message_id, media_type):
    cursor.execute("SELECT media_file FROM messages WHERE id = ? AND entity_id = ? AND media_type = ?", 
                 (message_id, entity_id, media_type))
    result = cursor.fetchone()
    return result is not None and result[0] is not None and os.path.exists(result[0])

async def get_web_preview_data(message):
    preview_data = {
        'title': None,
        'description': None,
        'url': None,
        'site_name': None,
        'image_url': None
    }
    
    if hasattr(message, 'web_preview') and message.web_preview:
        if hasattr(message.web_preview, 'title'):
            preview_data['title'] = message.web_preview.title
        if hasattr(message.web_preview, 'description'):
            preview_data['description'] = message.web_preview.description
        if hasattr(message.web_preview, 'url'):
            preview_data['url'] = message.web_preview.url
        if hasattr(message.web_preview, 'site_name'):
            preview_data['site_name'] = message.web_preview.site_name
        if hasattr(message.web_preview, 'image'):
            preview_data['image_url'] = message.web_preview.image
    
    elif isinstance(message.media, MessageMediaWebPage) and message.media.webpage:
        webpage = message.media.webpage
        if hasattr(webpage, 'title'):
            preview_data['title'] = webpage.title
        if hasattr(webpage, 'description'):
            preview_data['description'] = webpage.description
        if hasattr(webpage, 'url'):
            preview_data['url'] = webpage.url
        if hasattr(webpage, 'site_name'):
            preview_data['site_name'] = webpage.site_name
        if hasattr(webpage, 'photo'):
            preview_data['image_url'] = "web_preview_photo"
    
    return json.dumps(preview_data) if any(preview_data.values()) else None

def get_emoji_string(reaction):
    try:
        if hasattr(reaction, 'emoticon'):
            return reaction.emoticon
        elif hasattr(reaction, 'document_id'):
            return f"CustomEmoji:{reaction.document_id}"
        elif hasattr(reaction, 'emoji'):
            return reaction.emoji
        elif hasattr(reaction, 'reaction'):
            if isinstance(reaction.reaction, str):
                return reaction.reaction
            return get_emoji_string(reaction.reaction)
        elif isinstance(reaction, str):
            return reaction
        else:
            return str(reaction)
    except Exception as e:
        print(f"Error processing reaction: {e}")
        return "Unknown"

async def get_channel_name_from_message(client, message):
    try:
        if hasattr(message, 'peer_id') and message.peer_id:
            channel_entity = await client.get_entity(message.peer_id)
            if hasattr(channel_entity, 'title'):
                return channel_entity.title
    except Exception as e:
        print(f"Error getting channel name: {str(e)}")
    return None

async def process_message(client, message, cursor, entity_id, extraction_time, download_media=False):
    """Process a single message and insert it into the database."""
    message_dict = message.to_dict()
    id = message_dict["id"]
    date = message_dict["date"].isoformat()
    text = message_dict.get("message", None)
    media_type = None
    media_file = None
    media_hash = None
    is_service_message = False
    is_voice_message = False
    is_pinned = message.pinned
    
    if hasattr(message, 'action') and message.action:
        action_dict = message.action.to_dict()
        action_type = action_dict["_"]
        
        if action_type == "MessageActionChatAddUser":
            user_ids = action_dict.get("users", [])
            user_names = []
            for user_id in user_ids:
                try:
                    user = await client.get_entity(user_id)
                    if hasattr(user, "first_name") and user.first_name:
                        name = user.first_name
                        if hasattr(user, "last_name") and user.last_name:
                            name += f" {user.last_name}"
                    else:
                        name = f"User {user_id}"
                    user_names.append(name)
                except Exception as e:
                    print(f"Error getting user {user_id}: {str(e)}")
                    user_names.append(f"User {user_id}")
            text = f"<service>{', '.join(filter(None, user_names))} joined the group</service>"
            is_service_message = True
        elif action_type == "MessageActionChatDeleteUser":
            user_id = action_dict.get("user_id")
            try:
                user = await client.get_entity(user_id)
                if hasattr(user, "first_name") and user.first_name:
                    name = user.first_name
                    if hasattr(user, "last_name") and user.last_name:
                        name += f" {user.last_name}"
                else:
                    name = f"User {user_id}"
            except Exception as e:
                print(f"Error getting user {user_id}: {str(e)}")
                name = f"User {user_id}"
            text = f"<service>{name} left the group</service>"
            is_service_message = True
        elif action_type == "MessageActionChatJoinedByLink":
            try:
                if message.sender:
                    user_name = message.sender.first_name
                    if hasattr(message.sender, "last_name") and message.sender.last_name:
                        user_name += f" {message.sender.last_name}"
                else:
                    user_name = "Someone"
            except:
                user_name = "Someone"
            text = f"<service>{user_name} joined the group via invite link</service>"
            is_service_message = True
        elif action_type == "MessageActionChannelCreate":
            title = action_dict.get("title", "this channel")
            text = f"<service>Channel {title} created</service>"
            is_service_message = True
        elif action_type == "MessageActionChatCreate":
            title = action_dict.get("title", "this group")
            text = f"<service>Group {title} created</service>"
            is_service_message = True
        elif action_type == "MessageActionGroupCall":
            if action_dict.get("duration"):
                text = f"<service>Group call ended</service>"
            else:
                text = f"<service>Group call started</service>"
            is_service_message = True
        elif action_type == "MessageActionChatEditTitle":
            title = action_dict.get("title", "")
            text = f"<service>Group name changed to: {title}</service>"
            is_service_message = True
        else:
            text = f"<service>Service message: {action_type}</service>"
            is_service_message = True
    
    web_preview = await get_web_preview_data(message)
    
    if message.media:
        media_type = message_dict["media"]["_"]
        
        if media_type == "MessageMediaDocument":
            if hasattr(message.media, "document") and hasattr(message.media.document, "attributes"):
                for attr in message.media.document.attributes:
                    if hasattr(attr, "_") and attr._ == "DocumentAttributeAudio":
                        if hasattr(attr, "voice") and attr.voice:
                            is_voice_message = True
        
        if download_media:
            if not await media_exists(cursor, entity_id, id, media_type):
                try:
                    media_dir = os.path.join(output_folder, "media", str(entity_id))
                    os.makedirs(media_dir, exist_ok=True)
                    media_file = await message.download_media(file=media_dir)
                    if media_file:
                        media_hash = get_file_hash(media_file)
                except Exception as e:
                    print(f"Error downloading media from message {id}: {e}")
            else:
                cursor.execute("SELECT media_file, media_hash FROM messages WHERE id = ? AND entity_id = ?", 
                              (id, entity_id))
                result = cursor.fetchone()
                if result:
                    media_file, media_hash = result
    
    forwarded = str(message.fwd_from) if message.fwd_from else None
    from_id = str(message.from_id)
    user_id = extract_user_id(from_id)
    views = message.views
    
    sender_name = None
    
    if message.sender:
        if hasattr(message.sender, 'first_name') and message.sender.first_name:
            sender_name = message.sender.first_name
            if hasattr(message.sender, 'last_name') and message.sender.last_name:
                sender_name += f" {message.sender.last_name}"
        elif hasattr(message.sender, 'title'):
            sender_name = message.sender.title
    
    if not sender_name:
        try:
            channel_name = await get_channel_name_from_message(client, message)
            if channel_name:
                sender_name = channel_name
            elif message.fwd_from:
                if hasattr(message.fwd_from, 'from_name') and message.fwd_from.from_name:
                    sender_name = message.fwd_from.from_name
                elif message.fwd_from.channel_id:
                    try:
                        fwd_channel = await client.get_entity(message.fwd_from.channel_id)
                        if hasattr(fwd_channel, 'title'):
                            sender_name = f"{fwd_channel.title} (forwarded)"
                    except:
                        pass
        except Exception as e:
            print(f"Error determining message sender {id}: {e}")
    
    reply_to_msg_id = message.reply_to_msg_id if message.reply_to_msg_id else None
    quote_text = None
    
    if hasattr(message, 'reply_to') and message.reply_to:
        if hasattr(message.reply_to, 'quote_text'):
            quote_text = message.reply_to.quote_text
    
    reactions_json = None
    if hasattr(message, 'reactions') and message.reactions:
        reactions_list = []
        for reaction in message.reactions.results:
            emoji = get_emoji_string(reaction.reaction)
            count = reaction.count
            reactions_list.append({"emoji": emoji, "count": count})
            cursor.execute("INSERT OR IGNORE INTO reactions VALUES (?, ?, ?, ?)",
                          (int(id), int(entity_id), str(emoji), int(count)))
        reactions_json = json.dumps(reactions_list)
    
    cursor.execute("""
    INSERT OR IGNORE INTO messages 
    (id, entity_id, date, text, media_type, media_file, media_hash, forwarded, from_id, views, 
    sender_name, reply_to_msg_id, reactions, web_preview, extraction_time, is_service_message,
    is_voice_message, is_pinned, user_id) 
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (int(id), int(entity_id), date, text, media_type, media_file, media_hash, forwarded, from_id, 
         views if views is not None else 0, sender_name, 
         int(reply_to_msg_id) if reply_to_msg_id is not None else None, 
         reactions_json, web_preview, extraction_time, is_service_message, is_voice_message, is_pinned, user_id))
    
    if reply_to_msg_id:
        cursor.execute("INSERT OR IGNORE INTO replies VALUES (?, ?, ?, ?)",
                      (int(id), int(entity_id), int(reply_to_msg_id), quote_text))
    
    if message.buttons:
        for i, row in enumerate(message.buttons):
            for j, button in enumerate(row):
                cursor.execute("INSERT OR IGNORE INTO buttons VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (int(id), int(entity_id), int(i), int(j), str(button.text), 
                                str(button.data) if button.data else None, 
                                str(button.url) if button.url else None))
    
    if text and not is_service_message:
        soup = BeautifulSoup(text, "html.parser")
        for link in soup.find_all('a'):
            cursor.execute("INSERT OR IGNORE INTO buttons VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (int(id), int(entity_id), 0, 0, str(link.text), None, str(link['href'])))
    
    return id

async def process_entity(client, entity_id, entity_name, entity, limit=None, download_media=False):
    print(f"\nProcessing: {entity_name} (ID: {entity_id})")
    print(f"Checkpoint interval: {checkpoint_interval} messages")
    
    if isinstance(entity, ChannelForbidden):
        print(f"The entity {entity_name} (ID: {entity_id}) is not accessible. It may have been deleted or you lack permission to access it.")
        return

    sanitized_name = sanitize_filename(f"{entity_id}_{entity_name}")
    final_db_path = os.path.join(output_folder, f"{sanitized_name}.db")
    working_db_path = get_working_db_path(final_db_path)
    
    # Clean up any problematic auxiliary files first
    cleanup_database_files(working_db_path)
    
    # Get database connection with retry logic
    conn = await get_db_connection(working_db_path)
    cursor = conn.cursor()
    
    await execute_with_retry(cursor, """
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER,
        entity_id INTEGER,
        date TEXT,
        text TEXT,
        media_type TEXT,
        media_file TEXT,
        media_hash TEXT,
        forwarded TEXT,
        from_id TEXT,
        views INTEGER,
        sender_name TEXT,
        reply_to_msg_id INTEGER,
        reactions TEXT,
        web_preview TEXT,
        extraction_time TEXT,
        is_service_message BOOLEAN,
        is_voice_message BOOLEAN,
        is_pinned BOOLEAN,
        user_id TEXT,
        PRIMARY KEY (id, entity_id)
    )""")
    
    await execute_with_retry(cursor, """
    CREATE TABLE IF NOT EXISTS buttons (
        message_id INTEGER,
        entity_id INTEGER,
        row INTEGER,
        column INTEGER,
        text TEXT,
        data TEXT,
        url TEXT,
        UNIQUE(message_id, entity_id, row, column)
    )""")
    
    await execute_with_retry(cursor, """
    CREATE TABLE IF NOT EXISTS replies (
        message_id INTEGER,
        entity_id INTEGER,
        reply_to_msg_id INTEGER,
        quote_text TEXT,
        UNIQUE(message_id, entity_id)
    )""")
    
    await execute_with_retry(cursor, """
    CREATE TABLE IF NOT EXISTS reactions (
        message_id INTEGER,
        entity_id INTEGER,
        emoji TEXT,
        count INTEGER,
        UNIQUE(message_id, entity_id, emoji)
    )""")
    
    extraction_time = datetime.datetime.now(datetime.timezone.utc).isoformat()
    
    message_count = 0

    try:
        async for message in client.iter_messages(entity, limit=limit):
            id = await process_message(client, message, cursor, entity_id, extraction_time, download_media)
            
            conn.commit()
            
            message_count += 1
            
            # Create checkpoint every N messages
            if message_count % checkpoint_interval == 0:
                checkpoint_progress(working_db_path, final_db_path, message_count)
            
            print(f"Message {id} processed ({message_count} total)", end='\r')
        
        print(f"\nAll messages from {entity_name} have been processed.")
    except errors.FloodWaitError as e:
        print(f'A flood error occurred. Waiting {e.seconds} seconds before continuing.')
        await asyncio.sleep(e.seconds)
    except errors.ChannelPrivateError:
        print(f"Cannot access entity {entity_name} (ID: {entity_id}). It may be private or you may have been banned.")
    finally:
        conn.close()
        # Copy database to final location if using local temp
        copy_to_final_location(working_db_path, final_db_path)
    
    generate_html(final_db_path, sanitized_name, entity_id)

async def update_entity(client, entity_id, entity_name, entity, download_media=False):
    print(f"\nUpdating: {entity_name} (ID: {entity_id})")
    print(f"Checkpoint interval: {checkpoint_interval} messages")
    
    sanitized_name = sanitize_filename(f"{entity_id}_{entity_name}")
    final_db_path = os.path.join(output_folder, f"{sanitized_name}.db")
    
    if not os.path.exists(final_db_path):
        print(f"No existing database found for {entity_name}. Creating new backup...")
        await process_entity(client, entity_id, entity_name, entity, download_media=download_media)
        return
    
    working_db_path = get_working_db_path(final_db_path)
    
    # If using local temp, copy existing database to temp location first
    if use_local_temp and working_db_path != final_db_path:
        import shutil
        print(f"Copying existing database to temp location for processing...")
        os.makedirs(local_temp_folder, exist_ok=True)
        shutil.copy2(final_db_path, working_db_path)
    
    # Clean up any problematic auxiliary files first
    cleanup_database_files(working_db_path)
    
    # Get database connection with retry logic
    conn = await get_db_connection(working_db_path)
    cursor = conn.cursor()
    
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='messages'")
    if not cursor.fetchone():
        print(f"Database exists but doesn't have the correct structure. Creating new backup...")
        conn.close()
        await process_entity(client, entity_id, entity_name, entity, download_media=download_media)
        return
    
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='messages'")
    table_schema = cursor.fetchone()[0]
    
    if 'is_service_message' not in table_schema:
        print("Updating database schema to include service message information...")
        cursor.execute("ALTER TABLE messages ADD COLUMN is_service_message BOOLEAN DEFAULT 0")
    
    if 'is_voice_message' not in table_schema:
        print("Updating database schema to include voice message information...")
        cursor.execute("ALTER TABLE messages ADD COLUMN is_voice_message BOOLEAN DEFAULT 0")
    
    if 'is_pinned' not in table_schema:
        print("Updating database schema to include pinned message information...")
        cursor.execute("ALTER TABLE messages ADD COLUMN is_pinned BOOLEAN DEFAULT 0")
        
    if 'user_id' not in table_schema:
        print("Updating database schema to include clean user ID information...")
        cursor.execute("ALTER TABLE messages ADD COLUMN user_id TEXT")
        
        print("Processing existing records to extract user IDs...")
        cursor.execute("SELECT id, entity_id, from_id FROM messages")
        for row in cursor.fetchall():
            msg_id, entity_id, from_id = row
            user_id = extract_user_id(from_id)
            if user_id:
                cursor.execute("UPDATE messages SET user_id = ? WHERE id = ? AND entity_id = ?", 
                              (user_id, msg_id, entity_id))
    
    conn.commit()
    
    # Check if replies table has quote_text column
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='replies'")
    replies_schema = cursor.fetchone()
    
    if replies_schema:
        if 'quote_text' not in replies_schema[0]:
            print("Updating replies table to include quote text information...")
            cursor.execute("ALTER TABLE replies ADD COLUMN quote_text TEXT")
            conn.commit()
    else:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS replies (
            message_id INTEGER,
            entity_id INTEGER,
            reply_to_msg_id INTEGER,
            quote_text TEXT,
            UNIQUE(message_id, entity_id)
        )""")
        conn.commit()
    
    extraction_time = datetime.datetime.now(datetime.timezone.utc).isoformat()
    
    cursor.execute("SELECT MAX(id) FROM messages WHERE entity_id = ?", (entity_id,))
    result = cursor.fetchone()
    last_msg_id = result[0] if result[0] is not None else 0
    
    cursor.execute("SELECT MIN(id) FROM messages WHERE entity_id = ?", (entity_id,))
    result = cursor.fetchone()
    first_msg_id = result[0] if result[0] is not None else 0
    
    print(f"Database contains messages from ID {first_msg_id} to {last_msg_id}")
    
    # Phase 1: Check for newer messages
    print("Phase 1: Checking for newer messages...")
    new_messages_count = 0
    older_messages_count = 0
    
    try:
        # Phase 1: Process newer messages
        async for message in client.iter_messages(entity):
            if message.id <= last_msg_id:
                break  
                
            id = await process_message(client, message, cursor, entity_id, extraction_time, download_media)
            
            conn.commit()
            new_messages_count += 1
            
            # Create checkpoint every N messages
            if new_messages_count % checkpoint_interval == 0:
                checkpoint_progress(working_db_path, final_db_path, new_messages_count)
            
            print(f"Message {id} processed ({new_messages_count} new)", end='\r')
        
        print(f"\nPhase 1 completed. {new_messages_count} new messages added.")
        
        # Phase 2: Check for older message gaps
        if first_msg_id > 1:  # Only if there might be older messages
            print(f"Phase 2: Checking for older messages before ID {first_msg_id}...")
            
            async for message in client.iter_messages(entity, offset_id=first_msg_id, reverse=False):
                if message.id >= first_msg_id:
                    break  # We've reached messages we already have
                    
                id = await process_message(client, message, cursor, entity_id, extraction_time, download_media)
                
                conn.commit()
                older_messages_count += 1
                
                # Create checkpoint every N messages
                if older_messages_count % checkpoint_interval == 0:
                    checkpoint_progress(working_db_path, final_db_path, new_messages_count + older_messages_count)
                
                print(f"Message {id} processed ({older_messages_count} older)", end='\r')
            
            if older_messages_count > 0:
                print(f"\nPhase 2 completed. {older_messages_count} older messages added.")
            else:
                print(f"\nPhase 2 completed. No older messages found.")
        else:
            print("No older messages to check for.")
        
        total_added = new_messages_count + older_messages_count
        print(f"\nUpdate completed. {total_added} total messages added to {entity_name} ({new_messages_count} newer + {older_messages_count} older).")
    except Exception as e:
        print(f"Error updating messages: {e}")
    finally:
        conn.close()
        # Copy database to final location if using local temp
        copy_to_final_location(working_db_path, final_db_path)
    
    generate_html(final_db_path, sanitized_name, entity_id)

def generate_html(db_name, chat_name, entity_id=None):
    # Clean up any problematic auxiliary files first
    cleanup_database_files(db_name)
    
    # Get database connection with retry logic
    conn = get_db_connection_sync(db_name)
    cursor = conn.cursor()
    
    entity_filter = ""
    params = ()
    
    if entity_id is not None:
        entity_filter = "WHERE m.entity_id = ?"
        params = (entity_id,)
    
    cursor.execute(f"""
    SELECT m.id, m.date, m.text, m.media_type, m.media_file, m.forwarded, m.from_id, m.views, 
           m.sender_name, m.reply_to_msg_id, m.reactions, m.entity_id, m.web_preview,
           GROUP_CONCAT(b.text || ',' || b.url, '|') as buttons,
           GROUP_CONCAT(r.emoji || ':' || r.count, ',') as reactions,
           m.is_service_message, m.is_voice_message, m.is_pinned, m.user_id
    FROM messages m 
    LEFT JOIN buttons b ON m.id = b.message_id AND m.entity_id = b.entity_id
    LEFT JOIN reactions r ON m.id = r.message_id AND m.entity_id = r.entity_id
    {entity_filter}
    GROUP BY m.id, m.entity_id
    ORDER BY m.date DESC
    """, params)
    messages = cursor.fetchall()
    
    # Create a lookup dictionary for all messages by ID
    message_lookup = {msg[0]: msg for msg in messages}
    
    # Function to get message by ID for the template
    def get_message_by_id(msg_id):
        try:
            msg_id = int(msg_id)
            return message_lookup.get(msg_id)
        except (ValueError, TypeError):
            return None
    
    # Function to get text preview of a message for reply display
    def get_reply_preview(msg_id, max_length=30):
        msg = get_message_by_id(msg_id)
        if not msg:
            return "Message not found"
        
        sender = msg[8] if msg[8] else "Unknown"
        text = msg[2]
        
        if not text:
            if msg[3]:  # Check if it has media
                text = f"Media message"
            elif msg[15]:  # Check if it's a service message
                text = "Service message"
            else:
                text = "Empty message"
        
        if len(text) > max_length:
            text = text[:max_length] + "..."
            
        return f"{sender}: {text}"
    
    # Function to convert absolute media paths to relative paths
    def get_relative_media_path(media_file):
        if not media_file:
            return None
        # Convert absolute path to relative path from HTML file location
        return os.path.relpath(media_file, output_folder)
    
    if entity_id is not None:
        date_groups = {}
        
        for message in messages:
            # Convert message tuple to list so we can modify the media path
            message_list = list(message)
            # Update media path to relative path (index 4 is media_file)
            if message_list[4]:
                message_list[4] = get_relative_media_path(message_list[4])
            message = tuple(message_list)
            
            date_str = message[1]
            if date_str and 'T' in date_str:
                try:
                    msg_date = datetime.datetime.fromisoformat(date_str)
                    day_str = msg_date.strftime("%B %d, %Y")
                except (ValueError, AttributeError):
                    if 'T' in date_str:
                        day_str = date_str.split('T')[0]
                    else:
                        day_str = "Unknown Date"
            else:
                day_str = "Unknown Date"
            
            if day_str not in date_groups:
                date_groups[day_str] = []
            
            date_groups[day_str].append(message)
        
        grouped_messages = [(date, msgs) for date, msgs in date_groups.items()]
    else:
        grouped_messages = []
        for message in messages:
            # Convert message tuple to list so we can modify the media path
            message_list = list(message)
            # Update media path to relative path (index 4 is media_file)
            if message_list[4]:
                message_list[4] = get_relative_media_path(message_list[4])
            message = tuple(message_list)
            
            date_str = message[1]
            if date_str and 'T' in date_str:
                day_str = date_str.split('T')[0]
            else:
                day_str = "Unknown Date"
            grouped_messages.append((day_str, [message]))
    
    conn.close()

    env = Environment(loader=FileSystemLoader('./'))
    template = env.get_template('template.html')
    
    output = template.render(
        chat_name=chat_name,
        grouped_messages=grouped_messages,
        entity_id=entity_id,
        os=os,
        get_url_from_forwarded=get_url_from_forwarded,
        json=json,
        get_message_by_id=get_message_by_id,
        get_reply_preview=get_reply_preview
    )
    
    html_filename = os.path.join(output_folder, f"{chat_name}.html")
    with open(html_filename, "w", encoding='utf-8') as f:
        f.write(output)
    
    print(f"HTML file generated: {html_filename}")

if __name__ == "__main__":
    asyncio.run(main())
