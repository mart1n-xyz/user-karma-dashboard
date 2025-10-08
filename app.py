import streamlit as st
import requests
from web3 import Web3
import os
from dotenv import load_dotenv
import pandas as pd
import numpy as np
import json
import time
from datetime import datetime, timedelta

# Load environment variables
load_dotenv()

# Load ABIs from files
def load_abi(filename):
    try:
        with open(f"abis/{filename}", 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        st.error(f"ABI file {filename} not found")
        return []

STAKE_MANAGER_ABI = load_abi("stake_manager.json")
STAKE_VAULT_ABI = load_abi("stake_vault.json")
VAULT_DATA_AGGREGATOR_ABI = load_abi("vault_data_aggregator.json")

# Contract addresses
VAULT_DATA_AGGREGATOR_ADDRESS = "0xad7AF86563Ab6055e64f1f42bddEa1b7F3c0C7cA"

# Rate limiting configuration
MAX_REQUESTS_PER_SECOND = 10
MAX_REQUESTS_PER_DAY = 100000
BATCH_SIZE = 50  # Max vaults per call

class RateLimiter:
    def __init__(self, max_per_second=MAX_REQUESTS_PER_SECOND, max_per_day=MAX_REQUESTS_PER_DAY):
        self.max_per_second = max_per_second
        self.max_per_day = max_per_day
        self.requests_today = 0
        self.last_request_time = 0
        self.day_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    
    def can_make_request(self):
        now = datetime.now()
        
        # Reset daily counter if it's a new day
        if now >= self.day_start + timedelta(days=1):
            self.requests_today = 0
            self.day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        
        # Check daily limit
        if self.requests_today >= self.max_per_day:
            return False, f"Daily limit of {self.max_per_day} requests reached"
        
        # Check per-second limit
        current_time = time.time()
        time_since_last = current_time - self.last_request_time
        if time_since_last < (1.0 / self.max_per_second):
            sleep_time = (1.0 / self.max_per_second) - time_since_last
            return False, f"Rate limit: wait {sleep_time:.2f} seconds"
        
        return True, ""
    
    def make_request(self):
        self.last_request_time = time.time()
        self.requests_today += 1

# Initialize rate limiter
if 'rate_limiter' not in st.session_state:
    st.session_state.rate_limiter = RateLimiter()

# Page configuration
st.set_page_config(
    page_title="SNT Staking Dashboard",
    page_icon="🔥",
    layout="wide",
    initial_sidebar_state="collapsed"  # This hides the sidebar
)

# Hide sidebar completely using CSS
st.markdown(
    """
    <style>
    .css-1d391kg {
        display: none;
    }
    .css-1y0tads {
        margin-left: 0px;
    }
    .css-1rs6os {
        margin-left: 0px;
    }
    section[data-testid="stSidebar"] {
        display: none;
    }
    </style>
    """,
    unsafe_allow_html=True
)

# Main header
st.title("User's Karma Dashboard")

# Contract Configuration
st.subheader("Your Details")

# StakeManagerTransparentProxy address
contract_address = "0xa5a82CCfE29d7f384E9A072991a1F6182C28e575"

# Input field for vault owner address
owner_address = st.text_input(
    "Address:",
    placeholder="0x...",
    help="Enter the address of the vault owner"
)

# Get RPC endpoint from Streamlit secrets (fallback to environment for backward compatibility)
try:
    rpc_endpoint = st.secrets["default"]["RPC_ENDPOINT"]
except (KeyError, FileNotFoundError):
    # Fallback to environment variable for local development without secrets.toml
    rpc_endpoint = os.getenv("RPC_ENDPOINT")

# Retrieve data button
if st.button("🔍 Retrieve Karma Stats", type="primary"):
    if not rpc_endpoint:
        st.error("Please set RPC_ENDPOINT in your .streamlit/secrets.toml file or .env file")
    elif not owner_address:
        st.error("Please provide a vault owner address")
    else:
        try:
            with st.spinner("Collecting data..."):
                # Initialize Web3
                w3 = Web3(Web3.HTTPProvider(rpc_endpoint))
                
                # Add POA middleware to handle Proof of Authority chains
                try:
                    from web3.middleware.proof_of_authority import ExtraDataToPOAMiddleware
                    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
                except ImportError:
                    st.warning("POA middleware not available. May have issues with POA chains.")
                
                if not w3.is_connected():
                    st.error("Failed to connect to RPC endpoint")
                else:
                    # Find deployment block using binary search
                    latest_block = w3.eth.block_number
                    
                    def has_code_at_block(block_num):
                        try:
                            code = w3.eth.get_code(contract_address, block_identifier=block_num)
                            return len(code) > 0
                        except:
                            return False
                    
                    # Binary search to find deployment block
                    left, right = 1, latest_block
                    deployment_block = None
                    
                    while left <= right:
                        mid = (left + right) // 2
                        if has_code_at_block(mid):
                            deployment_block = mid
                            right = mid - 1
                        else:
                            left = mid + 1
                    
                    if deployment_block:
                        # Now retrieve VaultRegistered logs
                            try:
                                # Create contract instance
                                contract = w3.eth.contract(
                                    address=Web3.to_checksum_address(contract_address),
                                    abi=STAKE_MANAGER_ABI
                                )
                                
                                # Get VaultRegistered event logs using get_logs
                                logs = contract.events.VaultRegistered.get_logs(
                                    from_block=deployment_block,
                                    to_block='latest'
                                )
                                
                                if logs:
                                    # Convert logs to pandas DataFrame for data science workflows
                                    vault_records = []
                                    
                                    # Get unique block numbers to fetch timestamps efficiently
                                    unique_blocks = list(set(log.blockNumber for log in logs))
                                    block_timestamps = {}
                                    
                                    # Estimate deployment timestamps using smart sampling
                                    if len(unique_blocks) > 0:
                                        # Sort blocks to process chronologically
                                        sorted_blocks = sorted(unique_blocks)
                                        
                                        api_call_count = [0]  # Use list to avoid nonlocal issues
                                        
                                        def fetch_block_timestamp(block_num):
                                                """Helper to fetch a single block timestamp via API"""
                                                try:
                                                    api_url = f"https://sepoliascan.status.network/api/v2/blocks/{block_num}"
                                                    response = requests.get(api_url, timeout=10)
                                                    api_call_count[0] += 1
                                                    if response.status_code == 200:
                                                        block_data = response.json()
                                                        timestamp_str = block_data.get('timestamp')
                                                        if timestamp_str:
                                                            timestamp_dt = pd.to_datetime(timestamp_str)
                                                            return int(timestamp_dt.timestamp())
                                                    return None
                                                except:
                                                    return None
                                        
                                        # Start with first and second blocks to establish block time
                                        first_block = sorted_blocks[0]
                                        first_timestamp = fetch_block_timestamp(first_block)
                                        
                                        if first_timestamp is None:
                                            st.warning("Could not fetch first block timestamp, skipping estimation")
                                            for block in sorted_blocks:
                                                block_timestamps[block] = 0
                                        else:
                                            block_timestamps[first_block] = first_timestamp
                                            # If only one block, we're done
                                            if len(sorted_blocks) == 1:
                                                pass
                                            else:
                                                # Fetch second block to calculate average block time
                                                second_block = sorted_blocks[1]
                                                second_timestamp = fetch_block_timestamp(second_block)
                                                
                                                if second_timestamp is None:
                                                    # Fallback: assume 2 second block time (common for many chains)
                                                    avg_block_time = 2
                                                else:
                                                    block_timestamps[second_block] = second_timestamp
                                                    avg_block_time = (second_timestamp - first_timestamp) / (second_block - first_block)
                                                
                                                # Now estimate remaining blocks using smart sampling
                                                sampled_blocks = [first_block]
                                                if len(sorted_blocks) > 1:
                                                    sampled_blocks.append(second_block)
                                                
                                                # Process remaining blocks with day-boundary estimation
                                                for i in range(2 if len(sorted_blocks) > 1 else 1, len(sorted_blocks)):
                                                    current_block = sorted_blocks[i]
                                                    
                                                    # Find the most recent sampled block
                                                    last_sampled_block = sampled_blocks[-1]
                                                    last_sampled_timestamp = block_timestamps[last_sampled_block]
                                                    
                                                    # Estimate current block timestamp
                                                    estimated_timestamp = last_sampled_timestamp + (current_block - last_sampled_block) * avg_block_time
                                                    
                                                    # Check if we've crossed a day boundary (86400 seconds)
                                                    days_since_last = (estimated_timestamp - last_sampled_timestamp) / 86400
                                                    
                                                    if days_since_last >= 1.0 or (i == len(sorted_blocks) - 1):
                                                        # Fetch actual timestamp to recalibrate
                                                        actual_timestamp = fetch_block_timestamp(current_block)
                                                        
                                                        if actual_timestamp is not None:
                                                            block_timestamps[current_block] = actual_timestamp
                                                            sampled_blocks.append(current_block)
                                                            
                                                            # Recalculate block time based on latest sample
                                                            if len(sampled_blocks) >= 2:
                                                                recent_blocks = sampled_blocks[-2:]
                                                                time_diff = block_timestamps[recent_blocks[1]] - block_timestamps[recent_blocks[0]]
                                                                block_diff = recent_blocks[1] - recent_blocks[0]
                                                                avg_block_time = time_diff / block_diff
                                                        else:
                                                            # Use estimation if API fails
                                                            block_timestamps[current_block] = int(estimated_timestamp)
                                                    else:
                                                        # Use estimation for blocks within the same day
                                                        block_timestamps[current_block] = int(estimated_timestamp)
                                                
                                                # Fill in any missing blocks with interpolation
                                                for block in sorted_blocks:
                                                    if block not in block_timestamps:
                                                        # Find nearest sampled blocks for interpolation
                                                        lower_blocks = [b for b in sampled_blocks if b < block]
                                                        upper_blocks = [b for b in sampled_blocks if b > block]
                                                        
                                                        if lower_blocks and upper_blocks:
                                                            lower_block = max(lower_blocks)
                                                            upper_block = min(upper_blocks)
                                                            
                                                            # Linear interpolation
                                                            lower_ts = block_timestamps[lower_block]
                                                            upper_ts = block_timestamps[upper_block]
                                                            
                                                            ratio = (block - lower_block) / (upper_block - lower_block)
                                                            interpolated_ts = lower_ts + ratio * (upper_ts - lower_ts)
                                                            block_timestamps[block] = int(interpolated_ts)
                                                        elif lower_blocks:
                                                            # Extrapolate from last known block
                                                            lower_block = max(lower_blocks)
                                                            lower_ts = block_timestamps[lower_block]
                                                            estimated_ts = lower_ts + (block - lower_block) * avg_block_time
                                                            block_timestamps[block] = int(estimated_ts)
                                                        else:
                                                            # Fallback to first block estimation
                                                            estimated_ts = first_timestamp + (block - first_block) * avg_block_time
                                                            block_timestamps[block] = int(estimated_ts)
                                    
                                    for log in logs:
                                        deployment_timestamp = block_timestamps.get(log.blockNumber, 0)
                                        vault_records.append({
                                            'vault_address': log.args.vault,
                                            'deployer_address': log.args.owner, 
                                            'block_number': log.blockNumber,
                                            'deployment_timestamp': deployment_timestamp,
                                            'deployment_time': pd.to_datetime(deployment_timestamp, unit='s') if deployment_timestamp > 0 else pd.NaT,
                                            'transaction_hash': log.transactionHash.hex(),
                                            'transaction_index': log.transactionIndex,
                                            'log_index': log.logIndex,
                                            'block_hash': log.blockHash.hex()
                                        })
                                    
                                    # Create DataFrame with proper data types
                                    vault_df = pd.DataFrame(vault_records)
                                    
                                    # Optimize data types for performance and memory
                                    vault_df['vault_address'] = vault_df['vault_address'].astype('string')
                                    vault_df['deployer_address'] = vault_df['deployer_address'].astype('string')
                                    vault_df['block_number'] = vault_df['block_number'].astype('uint64')
                                    vault_df['deployment_timestamp'] = vault_df['deployment_timestamp'].astype('uint64')
                                    # deployment_time is already datetime, no conversion needed
                                    vault_df['transaction_hash'] = vault_df['transaction_hash'].astype('string')
                                    vault_df['transaction_index'] = vault_df['transaction_index'].astype('uint32')
                                    vault_df['log_index'] = vault_df['log_index'].astype('uint32')
                                    vault_df['block_hash'] = vault_df['block_hash'].astype('string')
                                    
                                    # Set vault_address as index for fast lookups
                                    vault_df.set_index('vault_address', inplace=True)
                                    
                                    # Filter vaults by owner address
                                    owner_vaults = vault_df[vault_df['deployer_address'].str.lower() == owner_address.lower()]
                                    
                                    if len(owner_vaults) == 0:
                                        st.warning(f"No vaults found for owner address: {owner_address}")
                                        st.session_state.vault_df = pd.DataFrame()
                                        st.session_state.vault_data_df = pd.DataFrame()
                                    else:
                                        # Store filtered DataFrame in session state
                                        st.session_state.vault_df = owner_vaults
                                        
                                        # Get vault addresses for detailed data retrieval
                                        vault_addresses = list(owner_vaults.reset_index()['vault_address'])
                                        total_vaults = len(vault_addresses)
                                    
                                        try:
                                                # Create aggregator contract instance
                                                aggregator_contract = w3.eth.contract(
                                                    address=Web3.to_checksum_address(VAULT_DATA_AGGREGATOR_ADDRESS),
                                                    abi=VAULT_DATA_AGGREGATOR_ABI
                                                )
                                            
                                                # Create batches
                                                batches = [vault_addresses[i:i + BATCH_SIZE] for i in range(0, len(vault_addresses), BATCH_SIZE)]
                                                total_batches = len(batches)
                                                
                                                all_vault_data = []
                                                rate_limiter = st.session_state.rate_limiter
                                            
                                                for i, batch in enumerate(batches):
                                                    # Check rate limiting
                                                    can_request, message = rate_limiter.can_make_request()
                                                    if not can_request:
                                                        if "wait" in message:
                                                            sleep_time = float(message.split("wait ")[1].split(" seconds")[0])
                                                            time.sleep(sleep_time)
                                                        else:
                                                            st.error(message)
                                                            break
                                                    
                                                
                                                    try:
                                                        # Make the contract call
                                                        batch_data = aggregator_contract.functions.getVaultsData(
                                                            Web3.to_checksum_address(contract_address),
                                                            [Web3.to_checksum_address(addr) for addr in batch]
                                                        ).call()
                                                        
                                                        # Record the request
                                                        rate_limiter.make_request()
                                                        
                                                        # Process the returned data safely
                                                        for j, vault_data in enumerate(batch_data):
                                                            try:
                                                                all_vault_data.append({
                                                                    'vault_address': vault_data[0],
                                                                    'owner': vault_data[1],
                                                                    'lock_until': int(vault_data[2]) if vault_data[2] is not None else 0,
                                                                    'staked_balance': int(vault_data[3]) if vault_data[3] is not None else 0,
                                                                    'mp_accrued': int(vault_data[4]) if vault_data[4] is not None else 0,
                                                                    'last_mp_update_time': int(vault_data[5]) if vault_data[5] is not None else 0,
                                                                    'rewards_accrued': int(vault_data[6]) if vault_data[6] is not None else 0,
                                                                    'success': bool(vault_data[7]) if vault_data[7] is not None else False
                                                                })
                                                            except (ValueError, TypeError, IndexError) as data_error:
                                                                st.warning(f"Error processing vault {j+1} in batch {i + 1}: {str(data_error)}")
                                                                # Add a failed entry for this vault
                                                                all_vault_data.append({
                                                                    'vault_address': batch[j] if j < len(batch) else 'unknown',
                                                                    'owner': '0x0000000000000000000000000000000000000000',
                                                                    'lock_until': 0,
                                                                    'staked_balance': 0,
                                                                    'mp_accrued': 0,
                                                                    'last_mp_update_time': 0,
                                                                    'rewards_accrued': 0,
                                                                    'success': False
                                                                })
                                                    
                                                    except Exception as batch_error:
                                                        st.warning(f"Error processing batch {i + 1}: {str(batch_error)}")
                                                        # Add failed entries for all vaults in this batch
                                                        for addr in batch:
                                                            all_vault_data.append({
                                                                'vault_address': addr,
                                                                'owner': '0x0000000000000000000000000000000000000000',
                                                                'lock_until': 0,
                                                                'staked_balance': 0,
                                                                'mp_accrued': 0,
                                                                'last_mp_update_time': 0,
                                                                'rewards_accrued': 0,
                                                                'success': False
                                                            })
                                                        continue
                                            
                                                if all_vault_data:
                                                    # Create DataFrame with vault data
                                                    vault_data_df = pd.DataFrame(all_vault_data)
                                                
                                                    # Convert data types and handle Wei values safely
                                                    vault_data_df['vault_address'] = vault_data_df['vault_address'].astype('string')
                                                    vault_data_df['owner'] = vault_data_df['owner'].astype('string')
                                                    
                                                    # Handle timestamps safely - convert to datetime
                                                    vault_data_df['lock_until'] = vault_data_df['lock_until'].apply(
                                                        lambda x: pd.to_datetime(x, unit='s') if x > 0 else pd.NaT
                                                    )
                                                    vault_data_df['last_mp_update_time'] = vault_data_df['last_mp_update_time'].apply(
                                                        lambda x: pd.to_datetime(x, unit='s') if x > 0 else pd.NaT
                                                    )
                                                    
                                                    # Keep Wei values as object type to handle large numbers
                                                    vault_data_df['staked_balance_wei'] = vault_data_df['staked_balance'].astype('object')
                                                    vault_data_df['mp_accrued_wei'] = vault_data_df['mp_accrued'].astype('object')
                                                    vault_data_df['rewards_accrued_wei'] = vault_data_df['rewards_accrued'].astype('object')
                                                    
                                                    # Convert to ETH using Python's native division to handle large numbers
                                                    vault_data_df['staked_balance_eth'] = vault_data_df['staked_balance'].apply(
                                                        lambda x: float(x) / 1e18 if x is not None else 0.0
                                                    )
                                                    vault_data_df['mp_accrued_eth'] = vault_data_df['mp_accrued'].apply(
                                                        lambda x: float(x) / 1e18 if x is not None else 0.0
                                                    )
                                                    vault_data_df['rewards_accrued_eth'] = vault_data_df['rewards_accrued'].apply(
                                                        lambda x: float(x) / 1e18 if x is not None else 0.0
                                                    )
                                                
                                                    # Merge deployment timestamp data from vault registration logs
                                                    if 'vault_df' in st.session_state and not st.session_state.vault_df.empty:
                                                        # Reset index to access vault_address as column for merge
                                                        vault_registration_df = st.session_state.vault_df.reset_index()
                                                        
                                                        # Merge deployment timestamps with vault data
                                                        vault_data_df = vault_data_df.merge(
                                                            vault_registration_df[['vault_address', 'deployment_timestamp', 'deployment_time']],
                                                            on='vault_address',
                                                            how='left'
                                                        )
                                                    
                                                    # Store in session state
                                                    st.session_state.vault_data_df = vault_data_df
                                                    
                                                    # Compute and store Karma totals
                                                    try:
                                                        # User total karma (sum of rewards across successful owner vaults)
                                                        user_success_df = vault_data_df[vault_data_df['success'] == True]
                                                        user_total_karma_wei = user_success_df['rewards_accrued'].sum()
                                                        user_total_karma = float(user_total_karma_wei) / 1e18
                                                        st.session_state.user_total_karma = user_total_karma
                                                    except Exception:
                                                        st.session_state.user_total_karma = 0.0
                                                    
                                                    # System total karma across all registered vaults
                                                    try:
                                                        all_vault_addresses = list(vault_df.reset_index()['vault_address'])
                                                        system_batches = [all_vault_addresses[i:i + BATCH_SIZE] for i in range(0, len(all_vault_addresses), BATCH_SIZE)]
                                                        system_total_karma_wei = 0
                                                        
                                                        for batch in system_batches:
                                                            # Respect rate limiting
                                                            can_request, message = st.session_state.rate_limiter.can_make_request()
                                                            if not can_request:
                                                                if "wait" in message:
                                                                    sleep_time = float(message.split("wait ")[1].split(" seconds")[0])
                                                                    time.sleep(sleep_time)
                                                                else:
                                                                    break
                                                            batch_data = aggregator_contract.functions.getVaultsData(
                                                                Web3.to_checksum_address(contract_address),
                                                                [Web3.to_checksum_address(addr) for addr in batch]
                                                            ).call()
                                                            st.session_state.rate_limiter.make_request()
                                                            for entry in batch_data:
                                                                try:
                                                                    entry_success = bool(entry[7]) if entry[7] is not None else False
                                                                    if entry_success:
                                                                        system_total_karma_wei += int(entry[6]) if entry[6] is not None else 0
                                                                except Exception:
                                                                    # Skip malformed entries
                                                                    pass
                                                        st.session_state.system_total_karma = float(system_total_karma_wei) / 1e18
                                                    except Exception:
                                                        st.session_state.system_total_karma = None
                                                    
                                                    # Compute user share of total karma (to 8 decimals)
                                                    try:
                                                        if st.session_state.system_total_karma and st.session_state.system_total_karma > 0:
                                                            share = st.session_state.user_total_karma / st.session_state.system_total_karma
                                                            st.session_state.user_karma_share = share
                                                        else:
                                                            st.session_state.user_karma_share = None
                                                    except Exception:
                                                        st.session_state.user_karma_share = None
                                                    
                                                else:
                                                    st.error("No vault data could be retrieved")
                                                
                                        except Exception as vault_data_error:
                                            st.error(f"Error retrieving detailed vault data: {str(vault_data_error)}")
                                    
                                else:
                                    st.warning("No VaultRegistered events found")
                                    st.session_state.vault_df = pd.DataFrame()
                                    
                            except Exception as log_error:
                                st.error(f"Error retrieving logs: {str(log_error)}")
                                st.session_state.vault_df = pd.DataFrame()
                        
                    else:
                        st.error("Could not find contract deployment block")
                        
        except Exception as e:
            st.error(f"Error: {str(e)}")

st.markdown("---")

# Karma summary (shown before vault data)
if 'vault_data_df' in st.session_state and not st.session_state.vault_data_df.empty:
    # Karma section
    st.subheader("✨ Karma")
    user_total_karma = st.session_state.get('user_total_karma', 0.0) or 0.0
    system_total_karma = st.session_state.get('system_total_karma', None)
    user_karma_share = st.session_state.get('user_karma_share', None)

    kcol1, kcol2, kcol3 = st.columns(3)
    with kcol1:
        st.metric("Your Karma", f"{user_total_karma:,.2f}")
    with kcol2:
        if system_total_karma is None:
            st.metric("System Total Karma", "—")
        else:
            st.metric("System Total Karma", f"{system_total_karma:,.2f}")
        with kcol3:
            if user_karma_share is None:
                st.metric("Share of Total Karma", "—")
            else:
                st.metric("Share of Total Karma", f"{user_karma_share * 100:.8f}%")

    st.markdown("---")

    # Vault Data
    
    
    vault_data_df = st.session_state.vault_data_df
    
    # Filter out failed queries
    successful_vaults = vault_data_df[vault_data_df['success'] == True].copy()
    failed_count = len(vault_data_df) - len(successful_vaults)
    
    if failed_count > 0:
        st.warning(f"⚠️ {failed_count} vault(s) failed to retrieve data")
    
    if len(successful_vaults) > 0:
       
        with st.expander("🔍 Detailed Vault Data", expanded=False):
            st.caption("⏰ All timestamps are displayed in UTC timezone")
            
            # Prepare display dataframe
            display_vault_df = successful_vaults[[
                'vault_address', 'owner', 'deployment_time', 'staked_balance_eth', 'mp_accrued_eth', 
                'rewards_accrued_eth', 'lock_until', 'last_mp_update_time'
            ]].copy()
            
            # Round numerical values for display
            display_vault_df['staked_balance_eth'] = display_vault_df['staked_balance_eth'].round(2)
            display_vault_df['mp_accrued_eth'] = display_vault_df['mp_accrued_eth'].round(2)
            display_vault_df['rewards_accrued_eth'] = display_vault_df['rewards_accrued_eth'].round(2)
            
            # Sort by staked balance descending
            display_vault_df = display_vault_df.sort_values('staked_balance_eth', ascending=False)
            
            # Column configuration for better display
            column_config = {
                "vault_address": st.column_config.TextColumn("Vault Address", width="medium"),
                "owner": st.column_config.TextColumn("Owner", width="medium"),
                "deployment_time": st.column_config.DatetimeColumn("Deployed (UTC)", width="medium"),
                "staked_balance_eth": st.column_config.NumberColumn("Staked Balance (SNT)", format="%.2f"),
                "mp_accrued_eth": st.column_config.NumberColumn("MP Accrued", format="%.2f"),
                "rewards_accrued_eth": st.column_config.NumberColumn("Karma Rewards", format="%.2f"),
                "lock_until": st.column_config.DatetimeColumn("Lock Until (UTC)"),
                "last_mp_update_time": st.column_config.DatetimeColumn("Last MP Update (UTC)")
            }
            
            st.dataframe(
                display_vault_df,
                column_config=column_config,
                hide_index=True,
                use_container_width=True
            )

    # Karma Funding Pool Power section
    st.markdown("---")
    st.subheader("Your Karma Funding Pool Power")
    
    # Input parameters
    col1, col2 = st.columns(2)
    
    with col1:
        st.markdown("**Status Network TVL**")
        tvl_eth = st.number_input(
            "Bridged ETH",
            min_value=0.0,
            value=5000.0,
            step=1.0,
            format="%.0f",
            help="Total Value Locked in bridged ETH"
        )
        
        annual_eth_yield = st.number_input(
            "Annual ETH Yield (%)",
            min_value=0.0,
            max_value=100.0,
            value=2.6,
            step=0.1,
            format="%.1f",
            help="Annual yield percentage for ETH"
        )
    
    with col2:
        st.markdown("**USD Parameters**")
        tvl_usd_millions = st.number_input(
            "Bridged USD (Millions)",
            min_value=0.0,
            value=20.0,
            step=1.0,
            format="%.0f",
            help="Total Value Locked in bridged USD (in millions)"
        )
        
        annual_usd_yield = st.number_input(
            "Annual USD Yield (%)",
            min_value=0.0,
            max_value=100.0,
            value=4.75,
            step=0.1,
            format="%.2f",
            help="Annual yield percentage for USD"
        )
    
    # Operations Commission (fixed)
    st.markdown("**Operations Commission: 30%**")
    
    # Calculations
    tvl_usd = tvl_usd_millions * 1_000_000  # Convert millions to actual USD
    
    # Annual funding pool size (excluding app fees) = TVL * yield * (1 - commission)
    commission_rate = 0.30
    
    annual_funding_pool_eth = tvl_eth * (annual_eth_yield / 100) * (1 - commission_rate)
    annual_funding_pool_usd = tvl_usd * (annual_usd_yield / 100) * (1 - commission_rate)
    
    # User's funding pool power = funding pool * user's share of total karma
    user_karma_share = st.session_state.get('user_karma_share', None)
    
    if user_karma_share is not None:
        user_funding_power_eth = annual_funding_pool_eth * user_karma_share
        user_funding_power_usd = annual_funding_pool_usd * user_karma_share
        
        # Display results
        st.markdown("---")
        st.markdown("**Your Funding Pool Power**")
        
        power_col1, power_col2 = st.columns(2)
        
        with power_col1:
            st.metric(
                "Annual ETH Allocation Power",
                f"{user_funding_power_eth:.2f} ETH",
                help="Your power to allocate ETH based on your Karma share"
            )
        
        with power_col2:
            st.metric(
                "Annual USD Allocation Power",
                f"${user_funding_power_usd:,.0f}",
                help="Your power to allocate USD based on your Karma share"
            )
        
        # Show breakdown
        with st.expander("Calculation Breakdown", expanded=False):
            st.markdown(f"""
            **Funding Pool Calculations:**
            - Annual ETH Funding Pool: {annual_funding_pool_eth:.2f} ETH
            - Annual USD Funding Pool: ${annual_funding_pool_usd:,.0f}
            
            **Your Share:**
            - Karma Share: {user_karma_share * 100:.8f}%
            
            **Your Allocation Power:**
            - ETH Power: {annual_funding_pool_eth:.2f} ETH × {user_karma_share:.8f} = {user_funding_power_eth:.2f} ETH
            - USD Power: ${annual_funding_pool_usd:,.0f} × {user_karma_share:.8f} = ${user_funding_power_usd:,.0f}
            """)
    else:
        st.info("Karma share not available. Please retrieve your karma stats first.")

else:
    st.info("Click 'Retrieve Karma Stats' to collect data from the blockchain.")
