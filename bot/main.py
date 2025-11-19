"""
iRacing Discord Bot
A specialized Discord bot for iRacing statistics, schedules, and team management.
"""
import asyncio
import re
import discord
from discord import app_commands
from discord.ext import commands
import os
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Tuple, Dict
from collections import Counter
from database import Database
from features.iracing import iRacingIntegration
from features.iracing_teams import iRacingTeamManager
from credential_manager import CredentialManager
from iracing_viz import iRacingVisualizer

# Bot setup
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True

bot = commands.Bot(command_prefix='!', intents=intents, help_command=None)

# Initialize components
db = Database()
iracing_viz = iRacingVisualizer()

# iRacing integration
credential_manager = CredentialManager()
iracing_credentials = credential_manager.get_iracing_credentials()

if iracing_credentials:
    iracing_email, iracing_password = iracing_credentials
    iracing = iRacingIntegration(db, iracing_email, iracing_password)
    print("✅ iRacing integration enabled")
else:
    print("⚠️ iRacing integration disabled (no credentials found)")
    print("   Set IRACING_USERNAME and IRACING_PASSWORD in .env")
    iracing = None

# Team management
iracing_teams = iRacingTeamManager(db)

# Cache variables for autocomplete
_series_autocomplete_cache = None
_series_cache_time = None
iracing_popularity_cache = {}  # {time_range: {'data': [(series, count), ...], 'timestamp': datetime}}

@bot.event
async def on_ready():
    """Bot startup event"""
    print(f'✅ {bot.user} has connected to Discord!')
    print(f'📊 Connected to {len(bot.guilds)} guild(s)')

    # Sync commands
    try:
        synced = await bot.tree.sync()
        print(f"✅ Synced {len(synced)} slash command(s)")
    except Exception as e:
        print(f"❌ Failed to sync commands: {e}")

# ===== Helper Functions =====

async def get_iracing_name(interaction: discord.Interaction) -> Optional[str]:
    """Get iRacing name for a Discord user"""
    if not iracing:
        await interaction.response.send_message(
            "❌ iRacing integration is not configured.",
            ephemeral=True
        )
        return None

    iracing_name = iracing.get_linked_account(interaction.user.id)
    if not iracing_name:
        await interaction.response.send_message(
            "❌ You haven't linked your iRacing account yet!\nUse `/iracing_link` to link your account.",
            ephemeral=True
        )
        return None

    return iracing_name

def season_id_to_year_quarter(season_id: int) -> str:
    """
    Convert iRacing season ID to year and quarter format.
    iRacing runs 4 seasons per year (quarters).

    Args:
        season_id: iRacing season ID

    Returns:
        String like "2025 S1" or "2024 S4"
    """
    # Reference point: Season 5513 = 2025 Season 1 (updated from actual API data)
    # Each season is +1, 4 seasons per year
    reference_season = 5513
    reference_year = 2025
    reference_quarter = 1

    # Calculate offset from reference (negative = past, positive = future)
    offset = season_id - reference_season

    # Calculate total quarters from reference point
    total_quarters = reference_quarter + offset

    # Calculate year and quarter
    # If offset is negative, we go backwards in time
    years_offset = 0
    quarter = total_quarters

    while quarter <= 0:
        years_offset -= 1
        quarter += 4

    while quarter > 4:
        years_offset += 1
        quarter -= 4

    year = reference_year + years_offset

    return f"{year} S{quarter}"

def season_string_to_id(season_str: str) -> int:
    """
    Convert a human-friendly season label (e.g., "2025 S1") into the numeric season_id.

    Accepts forms like "2025 S1", "2025 season 1", or the raw numeric id.
    """
    if not season_str:
        raise ValueError("Season string cannot be empty")

    normalized = season_str.strip().upper()

    if normalized.isdigit():
        return int(normalized)

    normalized = normalized.replace("SEASON", "S")
    normalized = re.sub(r"\s+", "", normalized)

    match = re.match(r"^(\d{4})S([1-4])$", normalized)
    if not match:
        raise ValueError(f"Invalid season format '{season_str}'. Use values like '2025 S1'.")

    year = int(match.group(1))
    quarter = int(match.group(2))

    reference_season = 5513  # 2025 Season 1
    reference_year = 2025
    reference_quarter = 1

    years_offset = year - reference_year
    quarters_offset = quarter - reference_quarter
    total_offset = years_offset * 4 + quarters_offset

    return reference_season + total_offset

async def compute_series_popularity(time_range: str, limit: int = 10) -> List[Tuple[str, int]]:
    """
    Compute series popularity by participant count.
    First checks database for historical data, falls back to live API if insufficient data.

    Args:
        time_range: 'season', 'weekly', 'yearly', or 'all_time'
        limit: Number of top series to return

    Returns:
        List of (series_name, participant_count) tuples sorted by popularity
    """
    if not iracing:
        return []

    # Get current time info
    now = datetime.now(timezone.utc)
    current_year = now.year
    current_quarter = (now.month - 1) // 3 + 1  # 1-4

    # Try database first (for historical tracking)
    if db:
        try:
            historical_data = db.get_participation_data(time_range, current_year, current_quarter, limit)
            if historical_data:
                print(f"📊 Using historical data from database for {time_range}")
                return historical_data
        except Exception as e:
            print(f"⚠️ Error fetching historical data, falling back to live API: {e}")

    # Fall back to live API (ONLY works for currently active series)
    # Note: iRacing API doesn't provide historical standings data
    print(f"📡 Fetching live participation data from iRacing API")
    client = await iracing._get_client()
    all_seasons = await client.get_series_seasons()

    if not all_seasons:
        return []

    # Get only currently ACTIVE series (all ~147 series running right now)
    active_seasons = [s for s in all_seasons if s.get('active', False)]
    print(f"  Found {len(active_seasons)} currently active series")

    # Count participants per series
    series_participation = {}

    # Limit to avoid rate limiting (process top 100)
    seasons_to_check = active_seasons[:100]

    for season in seasons_to_check:
        series_id = season.get('series_id')
        season_id = season.get('season_id')
        car_class_ids = season.get('car_class_ids', [])

        if not car_class_ids:
            continue

        car_class_id = car_class_ids[0]

        try:
            standings = await client.get_series_stats(season_id, car_class_id)

            if standings and isinstance(standings, dict):
                series_name = standings.get('series_name', f'Series {series_id}')
                participant_count = 0

                if 'chunk_info' in standings:
                    chunk_info = standings['chunk_info']
                    if isinstance(chunk_info, dict) and 'rows' in chunk_info:
                        participant_count = chunk_info['rows']

                if participant_count > 0:
                    if series_name not in series_participation:
                        series_participation[series_name] = 0
                    series_participation[series_name] += participant_count

        except Exception:
            continue

    # Sort and return top N
    sorted_series = sorted(series_participation.items(), key=lambda x: x[1], reverse=True)[:limit]
    return sorted_series

# ===== Autocomplete Functions =====

async def series_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete function for series names"""
    global _series_autocomplete_cache, _series_cache_time

    if not iracing:
        print("⚠️ Series autocomplete: iRacing integration not available")
        return []

    try:
        import asyncio
        import time

        # Use cached data if less than 5 minutes old
        current_time = time.time()
        if _series_autocomplete_cache and _series_cache_time and (current_time - _series_cache_time) < 300:
            all_series = _series_autocomplete_cache
            print(f"✅ Series autocomplete: Using cached data ({len(all_series)} series)")
        else:
            # Get all series with increased timeout (API can take 10+ seconds)
            all_series = await asyncio.wait_for(iracing.get_current_series(), timeout=15.0)

            if not all_series:
                print(f"⚠️ Series autocomplete: No series data returned")
                # Use old cache if available
                if _series_autocomplete_cache:
                    all_series = _series_autocomplete_cache
                    print(f"⚠️ Using stale cache as fallback")
                else:
                    return []
            else:
                # Update cache
                _series_autocomplete_cache = all_series
                _series_cache_time = current_time
                print(f"✅ Series autocomplete: Loaded {len(all_series)} series (cache updated)")

        # Filter by current input
        current_lower = current.lower()

        # If no input yet, return top 25 series
        if not current_lower:
            matches = all_series[:25]
        else:
            matches = [
                s for s in all_series
                if current_lower in s.get('series_name', '').lower()
            ]

        # Return up to 25 choices (Discord limit)
        choices = [
            app_commands.Choice(
                name=s.get('series_name', 'Unknown')[:100],  # Discord limit is 100 chars
                value=s.get('series_name', 'Unknown')[:100]
            )
            for s in matches[:25]
        ]

        print(f"✅ Series autocomplete: Returning {len(choices)} choices for '{current}'")
        return choices

    except asyncio.TimeoutError:
        print(f"⚠️ Series autocomplete: Timeout fetching series data")
        # Use cached data if available
        if _series_autocomplete_cache:
            print(f"⚠️ Using cached data as timeout fallback ({len(_series_autocomplete_cache)} series)")
            all_series = _series_autocomplete_cache

            # Filter by current input
            current_lower = current.lower()
            if not current_lower:
                matches = all_series[:25]
            else:
                matches = [s for s in all_series if current_lower in s.get('series_name', '').lower()]

            return [
                app_commands.Choice(
                    name=s.get('series_name', 'Unknown')[:100],
                    value=s.get('series_name', 'Unknown')[:100]
                )
                for s in matches[:25]
            ]
        return []
    except Exception as e:
        print(f"❌ Series autocomplete error: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        return []

async def week_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[int]]:
    """Autocomplete function for week numbers with track names"""
    if not iracing:
        return [app_commands.Choice(name=f"Week {w}", value=w) for w in range(0, 13)]

    try:
        # Get namespace to access series parameter
        namespace = interaction.namespace
        series_name = getattr(namespace, 'series', None)

        if series_name:
            # Try to get actual week schedules for the series
            import asyncio
            client = await asyncio.wait_for(iracing._get_client(), timeout=2.0)
            if client:
                series_seasons = await client.get_series_seasons()

                # Find matching series
                for season in series_seasons:
                    schedules = season.get('schedules', [])
                    if not schedules:
                        continue

                    # Check if this season matches the selected series
                    first_schedule = schedules[0]
                    if series_name.lower() in first_schedule.get('series_name', '').lower():
                        # Build week choices with track names
                        week_choices = []

                        for week_schedule in schedules[:13]:  # Max 13 weeks
                            week_num = week_schedule.get('race_week_num')
                            track = week_schedule.get('track', {})
                            track_name = track.get('track_name', '')
                            track_config = track.get('config_name', '')

                            # Format: "Week 0: Daytona" or "Week 1: Spa - Grand Prix"
                            if track_config and track_config not in track_name:
                                name = f"Week {week_num}: {track_name} - {track_config}"
                            else:
                                name = f"Week {week_num}: {track_name}"

                            # Truncate if too long (Discord limit is 100 chars)
                            if len(name) > 100:
                                name = name[:97] + "..."

                            week_choices.append(app_commands.Choice(name=name, value=week_num))

                        if week_choices:
                            # Filter by current input
                            if current:
                                try:
                                    current_int = int(current)
                                    week_choices = [w for w in week_choices if w.value == current_int or str(current_int) in str(w.value)]
                                except ValueError:
                                    # Search by track name
                                    week_choices = [w for w in week_choices if current.lower() in w.name.lower()]

                            return week_choices[:25]

                        break

    except Exception as e:
        print(f"⚠️ Week autocomplete error: {e}")

    # Fallback to simple week numbers
    weeks = list(range(0, 13))
    if current:
        try:
            current_int = int(current)
            weeks = [w for w in weeks if str(w).startswith(str(current_int))]
        except ValueError:
            pass

    return [
        app_commands.Choice(name=f"Week {w}", value=w)
        for w in weeks[:25]
    ]

async def season_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[int]]:
    """Autocomplete function for season numbers with year/quarter"""
    if not iracing:
        return []

    try:
        # Get namespace to access other parameters
        namespace = interaction.namespace
        series_name = getattr(namespace, 'series', None)

        season_choices = []

        print(f"🔍 Season autocomplete called with series='{series_name}', current='{current}'")

        if series_name:
            # Try to get seasons for the specific series
            import asyncio
            try:
                client = await asyncio.wait_for(iracing._get_client(), timeout=5.0)
                if client:
                    seasons_data = await asyncio.wait_for(client.get_series_seasons(), timeout=10.0)

                # Find matching series and extract unique season info
                seen_seasons = set()
                for season in seasons_data:
                    season_id = season.get('season_id')
                    if season_id in seen_seasons:
                        continue

                    schedules = season.get('schedules', [])
                    for schedule in schedules:
                        if series_name.lower() in schedule.get('series_name', '').lower():
                            seen_seasons.add(season_id)

                            # Format: "2025 S1 (Active)" or "2024 S4"
                            year_quarter = season_id_to_year_quarter(season_id)
                            is_active = season.get('active', False)
                            name = f"{year_quarter}{' (Active)' if is_active else ''}"

                            season_choices.append(app_commands.Choice(name=name, value=season_id))
                            break

                    if season_choices:
                        # Sort by season ID descending (most recent first)
                        season_choices.sort(key=lambda x: x.value, reverse=True)

                        # Filter by current input
                        if current:
                            season_choices = [
                                s for s in season_choices
                                if current.lower() in s.name.lower() or current in str(s.value)
                            ]

                        print(f"✅ Season autocomplete returning {len(season_choices)} choices")
                        return season_choices[:25]
            except Exception as e:
                print(f"⚠️ Season autocomplete error: {e}")

        # Fallback: provide recent season IDs with year/quarter
        # Current season around 5516 (2025 S4), go back 20 seasons (5 years)
        base = 5516
        for season_id in range(base, base - 20, -1):
            year_quarter = season_id_to_year_quarter(season_id)
            is_current = (season_id == base)
            name = f"{year_quarter}{' (Current)' if is_current else ''}"
            season_choices.append(app_commands.Choice(name=name, value=season_id))

        # Filter by current input if provided
        if current:
            season_choices = [
                s for s in season_choices
                if current.lower() in s.name.lower() or current in str(s.value)
            ]

        return season_choices[:25]

    except Exception as e:
        print(f"❌ Season autocomplete error: {e}")
        # Fallback to basic season list with year/quarter
        base = 5760
        season_choices = []
        for season_id in range(base, base - 12, -1):  # 3 years worth
            year_quarter = season_id_to_year_quarter(season_id)
            season_choices.append(app_commands.Choice(name=year_quarter, value=season_id))

        return season_choices[:10]

async def season_label_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """
    Wrapper around season_autocomplete that returns string labels (e.g., '2025 S1').
    Useful for commands that accept the human-readable label instead of the raw ID.
    """
    base_choices = await season_autocomplete(interaction, current)

    label_choices: list[app_commands.Choice[str]] = []
    seen_labels: set[str] = set()

    for choice in base_choices:
        season_id = choice.value
        try:
            label = season_id_to_year_quarter(season_id)
        except Exception:
            continue

        if label in seen_labels:
            continue

        label_choices.append(app_commands.Choice(name=choice.name, value=label))
        seen_labels.add(label)

    return label_choices[:25]

async def track_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete function for track names"""
    if not iracing:
        return []

    try:
        # Get namespace to access series parameter
        namespace = interaction.namespace
        series_name = getattr(namespace, 'series', None)

        if series_name:
            # Get tracks used in this series
            import asyncio
            client = await asyncio.wait_for(iracing._get_client(), timeout=2.0)
            if client:
                series_seasons = await client.get_series_seasons()

                # Find matching series and extract tracks
                track_set = set()
                track_choices = []

                for season in series_seasons:
                    schedules = season.get('schedules', [])
                    if not schedules:
                        continue

                    # Check if this season matches the selected series
                    first_schedule = schedules[0]
                    if series_name.lower() in first_schedule.get('series_name', '').lower():
                        # Extract all unique tracks from this series
                        for schedule in schedules:
                            track = schedule.get('track', {})
                            track_id = track.get('track_id')
                            track_name = track.get('track_name', '')
                            track_config = track.get('config_name', '')

                            if not track_id or track_id in track_set:
                                continue

                            track_set.add(track_id)

                            # Format: "Spa-Francorchamps - Grand Prix"
                            if track_config and track_config not in track_name:
                                display_name = f"{track_name} - {track_config}"
                            else:
                                display_name = track_name

                            # Truncate if needed
                            if len(display_name) > 100:
                                display_name = display_name[:97] + "..."

                            track_choices.append(app_commands.Choice(
                                name=display_name,
                                value=display_name[:100]
                            ))

                        if track_choices:
                            # Sort alphabetically
                            track_choices.sort(key=lambda x: x.name)

                            # Filter by current input
                            if current:
                                track_choices = [
                                    t for t in track_choices
                                    if current.lower() in t.name.lower()
                                ]

                            return track_choices[:25]
                        break

    except Exception as e:
        print(f"⚠️ Track autocomplete error: {e}")

    return []

async def category_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete function for license categories"""
    categories = [
        app_commands.Choice(name="Oval", value="oval"),
        app_commands.Choice(name="Sports Car (Road)", value="sports_car_road"),
        app_commands.Choice(name="Formula Car (Road)", value="formula_car_road"),
        app_commands.Choice(name="Dirt Oval", value="dirt_oval"),
        app_commands.Choice(name="Dirt Road", value="dirt_road")
    ]

    if not current:
        return categories

    # Filter based on user input
    current_lower = current.lower()
    return [c for c in categories if current_lower in c.name.lower() or current_lower in c.value.lower()][:25]

# ===== iRacing Commands =====

@bot.tree.command(name="iracing_link", description="Link your Discord account to your iRacing account")
@app_commands.describe(driver_name="Your iRacing driver name (case-sensitive)")
async def iracing_link(interaction: discord.Interaction, driver_name: str):
    """Link Discord account to iRacing account"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured.", ephemeral=True)
        return

    await interaction.response.defer()

    try:
        # Search for the driver
        results = await iracing.search_drivers(driver_name)

        if not results:
            await interaction.followup.send(f"❌ No driver found with name '{driver_name}'")
            return

        # If exact match, use it; otherwise show options
        exact_match = next((r for r in results if r['display_name'].lower() == driver_name.lower()), None)

        if exact_match:
            # Link the account
            iracing.link_account(interaction.user.id, exact_match['cust_id'], exact_match['display_name'])
            await interaction.followup.send(
                f"✅ Successfully linked your Discord account to iRacing driver **{exact_match['display_name']}** (ID: {exact_match['cust_id']})"
            )
        else:
            # Show multiple matches
            match_list = "\n".join([
                f"• {r['display_name']} (ID: {r['cust_id']})"
                for r in results[:5]
            ])
            await interaction.followup.send(
                f"Found multiple drivers. Please use the exact name:\n{match_list}"
            )

    except Exception as e:
        await interaction.followup.send(f"❌ Error linking account: {str(e)}")

@bot.tree.command(name="iracing_profile", description="View iRacing driver profile and stats")
@app_commands.describe(driver="Driver name (leave blank to view your own)")
async def iracing_profile(interaction: discord.Interaction, driver: Optional[str] = None):
    """View iRacing driver profile"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured.", ephemeral=True)
        return

    await interaction.response.defer()

    try:
        # Determine which driver to look up
        if driver:
            target_name = driver
        else:
            target_name = iracing.get_linked_account(interaction.user.id)
            if not target_name:
                await interaction.followup.send(
                    "❌ You haven't linked your iRacing account yet!\nUse `/iracing_link` to link your account.",
                    ephemeral=True
                )
                return

        # Get profile data
        profile_data = await iracing.get_driver_profile(target_name)

        if not profile_data:
            await interaction.followup.send(f"❌ Could not find driver profile for '{target_name}'")
            return

        # Generate visualization
        viz_buffer = iracing_viz.create_driver_profile(profile_data)

        file = discord.File(viz_buffer, filename="profile.png")
        await interaction.followup.send(file=file)

    except Exception as e:
        await interaction.followup.send(f"❌ Error fetching profile: {str(e)}")

@bot.tree.command(name="iracing_schedule", description="View iRacing race schedule for a series or category")
@app_commands.describe(
    series="Series name (leave blank if using category)",
    category="Show all series in this category for current week",
    week="Which week to show: current/previous/upcoming/full or week number (1-12)"
)
@app_commands.choices(
    category=[
        app_commands.Choice(name="Oval", value="oval"),
        app_commands.Choice(name="Sports Car", value="sports_car"),
        app_commands.Choice(name="Formula Car", value="formula_car"),
        app_commands.Choice(name="Dirt Oval", value="dirt_oval"),
        app_commands.Choice(name="Dirt Road", value="dirt_road")
    ]
)
@app_commands.autocomplete(series=series_autocomplete)
async def iracing_schedule(interaction: discord.Interaction, series: str = None, category: str = None, week: str = "full"):
    """View series race schedule or category overview"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    await interaction.response.defer()

    try:
        # Get all series
        all_series = await iracing.get_current_series()
        if not all_series:
            await interaction.followup.send("❌ Failed to retrieve series data")
            return

        # Handle series-based schedule (takes priority if both series and category are provided)
        if series:
            # Find matching series (use partial match like meta command)
            series_match = None
            for s in all_series:
                if series.lower() in s.get('series_name', '').lower():
                    series_match = s
                    break

            if not series_match:
                await interaction.followup.send(f"❌ Series not found: '{series}'")
                return

            series_id = series_match.get('series_id')
            series_name = series_match.get('series_name')
            season_id = series_match.get('season_id')

            print(f"🔍 Schedule request: series_id={series_id}, season_id={season_id}, series_name={series_name}")

            # Get schedule for this series
            schedule = await iracing.get_series_schedule(series_id, season_id)

            print(f"📅 Schedule API returned {len(schedule) if schedule else 0} entries")

            if not schedule or len(schedule) == 0:
                await interaction.followup.send(f"❌ No schedule found for {series_name}")
                return

            # Create visualization
            image_buffer = iracing_viz.create_schedule_table(series_name, schedule, week)

            # Send image
            file = discord.File(fp=image_buffer, filename="schedule.png")
            await interaction.followup.send(file=file)

        # Handle category-based schedule
        elif category:
            # Filter series by category (category_id is a string, not a number)
            category_series = [s for s in all_series if s.get('category_id') == category]

            print(f"🔍 Looking for category_id='{category}', found {len(category_series)} series (before dedup)")

            # Deduplicate by series_id - keep only one season per series (prefer active=True)
            series_dict = {}
            for s in category_series:
                series_id = s.get('series_id')
                # If we haven't seen this series, or this one is active, use it
                if series_id not in series_dict or s.get('active'):
                    series_dict[series_id] = s

            category_series = list(series_dict.values())
            print(f"🔍 After deduplication: {len(category_series)} unique series")

            if not category_series:
                await interaction.followup.send(f"❌ No series found for category: {category}")
                return

            # Get current week track for each series (using cached data from get_current_series)
            series_tracks = []

            # Get all seasons data once (this contains schedules already)
            client = await iracing._get_client()
            all_seasons = await client.get_series_seasons()

            # Build a map of season_id -> season data for fast lookup
            seasons_map = {season.get('season_id'): season for season in all_seasons}

            for s in category_series:
                series_name = s.get('series_name')
                season_id = s.get('season_id')

                # Get the full season data with schedules
                season_data = seasons_map.get(season_id)
                if not season_data:
                    continue

                schedules = season_data.get('schedules', [])
                if not schedules:
                    continue

                # Calculate current week based on dates
                now = datetime.now(timezone.utc)
                current_week_num = 0

                # Debug: check first schedule entry
                if schedules and series_name == category_series[0].get('series_name'):
                    first_week = schedules[0]
                    print(f"🔍 First schedule entry keys for {series_name}: {list(first_week.keys())}")
                    print(f"🔍 First week start_date: {first_week.get('start_date')}")
                    print(f"🔍 First week race_week_num: {first_week.get('race_week_num')}")
                    print(f"🔍 Total schedules: {len(schedules)}")
                    print(f"🔍 Current time: {now}")

                for week_data in schedules:
                    start_date = week_data.get('start_date')
                    if start_date:
                        try:
                            # Parse date string (format: "2025-10-28") and make it timezone-aware
                            week_start = datetime.fromisoformat(start_date)
                            # Make it timezone-aware (UTC)
                            week_start = week_start.replace(tzinfo=timezone.utc)
                            week_end = week_start + timedelta(days=7)

                            if week_start <= now < week_end:
                                current_week_num = week_data.get('race_week_num', 0)
                                print(f"✅ Found current week {current_week_num} for {series_name} (dates: {week_start.date()} to {week_end.date()})")
                                break
                        except Exception as e:
                            print(f"⚠️ Error parsing date {start_date}: {e}")
                            pass

                if current_week_num == 0 and series_name == category_series[0].get('series_name'):
                    print(f"⚠️ No current week found for {series_name}, defaulting to 0")

                # Find the current week's track
                for week_data in schedules:
                    if week_data.get('race_week_num') == current_week_num:
                        track = week_data.get('track', {})
                        track_name = track.get('track_name', 'Unknown') if isinstance(track, dict) else 'Unknown'
                        config_name = track.get('config_name', '') if isinstance(track, dict) else ''

                        if config_name and config_name not in track_name:
                            full_track_name = f"{track_name} - {config_name}"
                        else:
                            full_track_name = track_name

                        series_tracks.append({
                            'series_name': series_name,
                            'track_name': full_track_name,
                            'week_num': current_week_num + 1
                        })
                        break

            if not series_tracks:
                await interaction.followup.send(f"❌ No schedule data found for {category} series")
                return

            # Create category schedule visualization
            category_display_name = category.replace('_', ' ').title()
            image_buffer = iracing_viz.create_category_schedule_table(category_display_name, series_tracks)

            file = discord.File(fp=image_buffer, filename="category_schedule.png")
            await interaction.followup.send(file=file)

        else:
            await interaction.followup.send("❌ Please specify either a series name or a category")

    except Exception as e:
        await interaction.followup.send(f"❌ Error getting schedule: {str(e)}")
        print(f"❌ iRacing schedule error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_meta", description="View meta analysis for an iRacing series")
@app_commands.describe(
    series="Series name to analyze",
    season="Season number (optional, defaults to current)",
    week="Week number (optional, defaults to current)",
    track="Track name (optional, analyzes all tracks if not specified)"
)
@app_commands.autocomplete(
    series=series_autocomplete,
    week=week_autocomplete,
    season=season_autocomplete,
    track=track_autocomplete
)
async def iracing_meta(interaction: discord.Interaction, series: str, season: int = None, week: int = None, track: str = None):
    """View meta chart showing best cars for a series"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    # Send initial response immediately
    await interaction.response.send_message("🔄 Analyzing race data... This may take up to 60 seconds for detailed performance statistics.")

    try:
        # Get meta chart data with performance analysis
        # This call will now wait for the full analysis to complete
        meta_data = await iracing.get_meta_chart_data(series, season_id=season, week_num=week, track_name=track, force_analysis=True)

        if not meta_data:
            await interaction.edit_original_response(content=f"❌ Could not find series '{series}' or no data available")
            return

        series_name = meta_data.get('series_name', series)
        series_id = meta_data.get('series_id')
        car_data = meta_data.get('cars', [])
        track_name_result = meta_data.get('track_name')
        track_config = meta_data.get('track_config')
        week_num = meta_data.get('week', week or 'Current')
        season_analyzed = meta_data.get('season_analyzed')
        has_performance_data = meta_data.get('has_performance_data', False)

        # If no cars found after analysis, show error
        if not car_data:
            await interaction.edit_original_response(content=f"❌ No race data available for {series_name}. No recent races found to analyze.")
            return

        # Always create a professional chart if we have car data
        if has_performance_data and any(car.get('avg_lap_time') for car in car_data):
            # Use iRacing visualizer to create meta chart
            from iracing_viz import iRacingVisualizer
            viz = iRacingVisualizer()

            # Prepare track name for display
            display_track = track_name_result or "All Tracks"
            if track_name_result and track_config and track_config not in track_name_result:
                display_track = f"{track_name_result} - {track_config}"

            # Get total races analyzed
            total_races = meta_data.get('total_races_analyzed', 0)

            # Calculate total unique drivers across all cars
            # Just sum up the unique drivers per car (they're already counted)
            unique_drivers_count = sum(car.get('unique_drivers', 0) for car in car_data)

            # Get weather data if available
            weather_data = meta_data.get('weather', {})

            # Create the meta chart
            chart_image = await viz.create_meta_chart(
                series_name=series_name,
                track_name=display_track,
                week_num=week_num,
                car_data=car_data,
                total_races=total_races,
                unique_drivers=unique_drivers_count,
                weather_data=weather_data
            )

            # Send as file attachment
            file = discord.File(fp=chart_image, filename=f"meta_{series_name.replace(' ', '_')}_week{week_num}.png")

            # Create minimal embed with just the image
            chart_embed = discord.Embed(
                title=f"{series_name} - Meta Analysis",
                color=discord.Color.blue()
            )

            chart_embed.set_image(url=f"attachment://meta_{series_name.replace(' ', '_')}_week{week_num}.png")

            # Replace the loading message with the chart
            await interaction.edit_original_response(content=None, embed=chart_embed, attachments=[file])
        else:
            # If still no performance data after waiting, show what cars are available
            embed = discord.Embed(
                title=f"🏎️ {series_name}",
                description=f"Week {week_num} - No race data available yet for this track/series combination.\n\nShowing available cars:",
                color=discord.Color.orange()
            )

            if track_name_result:
                track_text = f"{track_name_result}"
                if track_config and track_config not in track_name_result:
                    track_text += f" - {track_config}"
                embed.add_field(name="📍 Track", value=track_text, inline=False)

            # Show car list
            car_list = []
            for idx, car in enumerate(car_data, 1):
                car_name = car.get('car_name', 'Unknown')
                car_list.append(f"{idx}. **{car_name}**")

            # Split into chunks
            chunk_size = 15
            for i in range(0, len(car_list), chunk_size):
                chunk = car_list[i:i+chunk_size]
                field_name = "🚗 Available Cars" if i == 0 else "🚗 Available Cars (cont.)"
                embed.add_field(name=field_name, value="\n".join(chunk), inline=False)

            embed.set_footer(text="No race results found for this series/track combination in recent seasons")

            await interaction.edit_original_response(content=None, embed=embed)

    except Exception as e:
        try:
            await interaction.edit_original_response(content=f"❌ Error getting meta data: {str(e)}")
        except:
            # If edit fails, try followup
            await interaction.followup.send(f"❌ Error getting meta data: {str(e)}")

        print(f"❌ iRacing meta error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_results", description="View recent iRacing race results for a driver")
@app_commands.describe(driver_name="Driver display name, real name, or customer ID (optional if linked)")
async def iracing_results(interaction: discord.Interaction, driver_name: str = None):
    """View driver's recent race results"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    await interaction.response.defer()

    try:
        cust_id = None
        display_name = driver_name

        # If no driver name provided, check for linked account
        if not driver_name:
            linked = await iracing.get_linked_iracing_id(interaction.user.id)
            if linked:
                cust_id, display_name = linked
            else:
                await interaction.followup.send(
                    "❌ No driver name provided and no linked account found.\n"
                    "Use `/iracing_link` to link your account or provide a driver name."
                )
                return
        else:
            # Search for driver
            results = await iracing.search_driver(driver_name)
            if not results or len(results) == 0:
                await interaction.followup.send(
                    f"❌ No driver found with name '{driver_name}'\n"
                    f"💡 Tip: Try the driver's customer ID for reliable results"
                )
                return
            cust_id = results[0].get('cust_id')
            display_name = results[0].get('display_name', driver_name)

        # Get recent races
        races = await iracing.get_driver_recent_races(cust_id, limit=10)

        if not races or len(races) == 0:
            await interaction.followup.send(f"❌ No recent races found for {display_name}")
            return

        # Look up track names for each race
        for race in races:
            # Track might be an object or a direct ID
            track_data = race.get('track')
            if isinstance(track_data, dict):
                # Track is an object with track_id and track_name
                track_id = track_data.get('track_id')
                track_name = track_data.get('track_name', 'Unknown Track')
                config_name = track_data.get('config_name', '')

                # Append config if it exists and isn't already in the name
                if config_name and config_name not in track_name:
                    track_name = f"{track_name} - {config_name}"

                race['track_name'] = track_name
            else:
                # Try to look up by track_id
                track_id = race.get('track_id')
                if track_id and (not race.get('track_name') or race.get('track_name') == 'Unknown Track'):
                    track_name = await iracing.get_track_name(track_id)
                    race['track_name'] = track_name

        # Generate visual table
        if not iracing_viz:
            # Fallback to simple embed if visualizer failed to load
            embed = discord.Embed(
                title=f"🏁 Recent Races - {display_name}",
                description=f"Last {len(races)} races",
                color=discord.Color.blue()
            )

            for i, race in enumerate(races):
                series_name = race.get('series_name', 'Unknown Series')
                track_name = race.get('track_name', 'Unknown Track')
                finish_pos = race.get('finish_position', 'N/A')
                start_pos = race.get('start_position', 'N/A')
                incidents = race.get('incidents', 'N/A')

                embed.add_field(
                    name=f"{i+1}. {series_name}",
                    value=f"**Track:** {track_name}\n**Finish:** P{finish_pos} (started P{start_pos})\n**Incidents:** {incidents}",
                    inline=False
                )

            await interaction.followup.send(embed=embed)
            return

        # Create visualization
        image_buffer = iracing_viz.create_recent_results_table(display_name, races)

        # Send as Discord file attachment
        file = discord.File(fp=image_buffer, filename="results.png")
        await interaction.followup.send(file=file)

    except Exception as e:
        await interaction.followup.send(f"❌ Error getting race results: {str(e)}")
        print(f"❌ iRacing results error: {e}")

@bot.tree.command(name="iracing_season_schedule", description="View full season schedule for an iRacing series")
@app_commands.describe(
    series_name="Series name",
    season="Season (e.g., '2025 S1', optional - uses current if not specified)"
)
@app_commands.autocomplete(
    series_name=series_autocomplete,
    season=season_label_autocomplete
)
async def iracing_season_schedule(interaction: discord.Interaction, series_name: str, season: str = None):
    """View complete season track rotation"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    await interaction.response.defer()

    try:
        # Get series info
        all_series = await iracing.get_current_series()
        if not all_series:
            await interaction.followup.send("❌ Failed to retrieve series data")
            return

        # Find matching series
        series_match = None
        for s in all_series:
            if series_name.lower() in s.get('series_name', '').lower():
                series_match = s
                break

        if not series_match:
            await interaction.followup.send(f"❌ Series not found: '{series_name}'")
            return

        series_id = series_match.get('series_id')
        series_full_name = series_match.get('series_name')

        # If season not specified, use current
        if season:
            try:
                season_id = season_string_to_id(season)
            except ValueError as err:
                await interaction.followup.send(f"❌ {err}")
                return
        else:
            season_id = series_match.get('season_id')

        # Get schedule
        schedule = await iracing.get_series_schedule(series_id, season_id)

        if not schedule or len(schedule) == 0:
            await interaction.followup.send(f"❌ No schedule found for {series_full_name}")
            return

        # Sort schedule by race week to ensure consistent visualization
        schedule_sorted = sorted(schedule, key=lambda entry: entry.get('race_week_num', 0))

        # Human-friendly season label
        season_label = season if season else None
        if not season_label:
            try:
                season_label = season_id_to_year_quarter(season_id)
            except Exception:
                season_label = "Current Season"

        # Gather date range for summary (if available)
        start_dates = []
        for week in schedule_sorted:
            start_date_raw = (
                week.get('start_date')
                or week.get('start_time')
                or week.get('start_date_time')
            )
            if start_date_raw:
                try:
                    dt = datetime.fromisoformat(str(start_date_raw).replace('Z', '+00:00'))
                    start_dates.append(dt)
                except Exception:
                    continue

        season_span = None
        if start_dates:
            season_span = f"{min(start_dates).strftime('%b %d, %Y')} - {max(start_dates).strftime('%b %d, %Y')}"

        if iracing_viz:
            try:
                image_buffer = iracing_viz.create_schedule_table(series_full_name, schedule_sorted, "full")

                safe_base = "".join(c if c.isalnum() else "_" for c in series_full_name.lower())
                filename = f"{safe_base or 'schedule'}_{season_id}_schedule.png"

                embed = discord.Embed(
                    title=f"📅 {series_full_name}",
                    description=f"{season_label} • {len(schedule_sorted)} weeks",
                    color=discord.Color.blue()
                )
                if season_span:
                    embed.add_field(name="Season Dates", value=season_span, inline=False)

                embed.set_footer(text="Generated by iRacing Discord Bot")
                embed.set_image(url=f"attachment://{filename}")

                file = discord.File(fp=image_buffer, filename=filename)
                await interaction.followup.send(embed=embed, file=file)
                return
            except Exception as viz_error:
                print(f"⚠️ Failed to render season schedule visualization: {viz_error}")
                import traceback
                traceback.print_exc()
                # Fallback to text embed below

        # Fallback text-based embed when visualizer unavailable
        embed = discord.Embed(
            title=f"📅 {series_full_name}",
            description=f"{season_label} • {len(schedule_sorted)} weeks",
            color=discord.Color.blue()
        )

        display_limit = min(len(schedule_sorted), 12)

        for i, week in enumerate(schedule_sorted[:display_limit]):
            week_num = week.get('race_week_num', i)
            track_name = week.get('track_name', 'Unknown Track')
            layout = week.get('track_layout', '')

            if layout and layout != track_name:
                track_display = f"{track_name} - {layout}"
            else:
                track_display = track_name

            embed.add_field(
                name=f"Week {week_num + 1}",
                value=track_display,
                inline=True
            )

        if len(schedule_sorted) > display_limit:
            embed.set_footer(text=f"Showing first {display_limit} of {len(schedule_sorted)} weeks")

        await interaction.followup.send(embed=embed)

        if len(schedule_sorted) > display_limit:
            remaining_lines = []
            for i, week in enumerate(schedule_sorted[display_limit:], start=display_limit):
                week_num = week.get('race_week_num', i)
                track_name = week.get('track_name', 'Unknown Track')
                layout = week.get('track_layout', '')

                if layout and layout != track_name:
                    track_display = f"{track_name} - {layout}"
                else:
                    track_display = track_name

                remaining_lines.append(f"Week {week_num + 1}: {track_display}")

            if remaining_lines:
                chunks = []
                chunk = []
                total_chars = 0

                for line in remaining_lines:
                    if total_chars + len(line) + 1 > 1900:
                        chunks.append("\n".join(chunk))
                        chunk = [line]
                        total_chars = len(line)
                    else:
                        chunk.append(line)
                        total_chars += len(line) + 1

                if chunk:
                    chunks.append("\n".join(chunk))

                for text_chunk in chunks:
                    await interaction.followup.send(f"```\n{text_chunk}\n```")

    except Exception as e:
        await interaction.followup.send(f"❌ Error getting schedule: {str(e)}")
        print(f"❌ iRacing schedule error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_server_leaderboard", description="Show iRating leaderboard for this Discord server")
@app_commands.describe(category="License category (oval/sports_car_road/formula_car_road/dirt_oval/dirt_road)")
@app_commands.autocomplete(category=category_autocomplete)
async def iracing_server_leaderboard(interaction: discord.Interaction, category: str = "sports_car_road"):
    """Show server-wide iRating rankings"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    await interaction.response.defer()

    try:
        # Rate limiting for expensive server leaderboard
        iracing_leaderboard_cooldown = int(os.getenv('IRACING_LEADERBOARD_COOLDOWN', '60'))  # 60 seconds
        rate_check = db.check_feature_rate_limit(
            interaction.user.id,
            'iracing_leaderboard',
            cooldown_seconds=iracing_leaderboard_cooldown
        )

        if not rate_check['allowed']:
            wait_seconds = rate_check.get('wait_seconds', 60)
            await interaction.followup.send(
                f"⏱️ Leaderboard cooldown! Please wait {wait_seconds} seconds before requesting another leaderboard."
            )
            return

        # Get all linked accounts in this guild
        guild_member_ids = [member.id for member in interaction.guild.members]

        if len(guild_member_ids) == 0:
            await interaction.followup.send("❌ No members in this server")
            return

        # Get linked iRacing accounts
        leaderboard_data = []

        for discord_id in guild_member_ids:
            linked = await iracing.get_linked_iracing_id(discord_id)
            if linked:
                cust_id, display_name = linked

                # Get profile to fetch current iRating
                profile = await iracing.get_driver_profile(cust_id)
                if profile:
                    licenses = profile.get('licenses', {})

                    # Map category names
                    category_map = {
                        'oval': 'oval',
                        'road': 'sports_car',
                        'dirt_oval': 'dirt_oval',
                        'dirt_road': 'dirt_road',
                        'formula_car': 'formula_car',
                        'formula': 'formula_car'
                    }

                    license_key = category_map.get(category.lower(), 'sports_car')

                    if license_key in licenses:
                        lic = licenses[license_key]
                        irating = lic.get('irating', 0)
                        sr = lic.get('safety_rating', 0.0)

                        # Get Discord member
                        member = interaction.guild.get_member(discord_id)
                        discord_name = member.display_name if member else "Unknown"

                        leaderboard_data.append({
                            'discord_name': discord_name,
                            'iracing_name': display_name,
                            'irating': irating,
                            'safety_rating': sr,
                            'cust_id': cust_id
                        })

        if len(leaderboard_data) == 0:
            await interaction.followup.send("❌ No linked iRacing accounts found in this server.\nUse `/iracing_link` to link your account!")
            return

        # Sort by iRating
        leaderboard_data.sort(key=lambda x: x['irating'], reverse=True)

        # Create visualization
        category_display = category.replace('_', ' ').title()

        if not iracing_viz:
            # Fallback to embed if visualizer not available
            embed = discord.Embed(
                title=f"🏆 {interaction.guild.name} - {category_display} Leaderboard",
                description=f"{len(leaderboard_data)} linked drivers",
                color=discord.Color.gold()
            )

            for i, driver in enumerate(leaderboard_data[:10]):
                rank_emoji = ["🥇", "🥈", "🥉"][i] if i < 3 else f"**{i+1}.**"
                embed.add_field(
                    name=f"{rank_emoji} {driver['discord_name']}",
                    value=f"iR: {driver['irating']:,} | SR: {driver['safety_rating']:.2f}\n*{driver['iracing_name']}*",
                    inline=False
                )

            if len(leaderboard_data) > 10:
                embed.set_footer(text=f"Showing top 10 of {len(leaderboard_data)} drivers")

            await interaction.followup.send(embed=embed)
            db.record_feature_usage(interaction.user.id, 'iracing_leaderboard')
        else:
            # Use visualization
            image_buffer = iracing_viz.create_server_leaderboard_table(
                interaction.guild.name,
                category_display,
                leaderboard_data
            )

            file = discord.File(fp=image_buffer, filename="server_leaderboard.png")
            await interaction.followup.send(file=file)
            db.record_feature_usage(interaction.user.id, 'iracing_leaderboard')

    except Exception as e:
        await interaction.followup.send(f"❌ Error generating leaderboard: {str(e)}")
        print(f"❌ Server leaderboard error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_win_rate", description="View win rate analysis for cars in a series")
@app_commands.describe(
    series_name="Series name (autocomplete available)",
    season="Season (e.g., '2025 S1', optional)",
    week="Week number (optional, defaults to current week)",
    track="Track name filter (optional)"
)
async def iracing_win_rate(interaction: discord.Interaction, series_name: str,
                           season: str = None, week: int = None, track: str = None):
    """View win rate and podium rate analysis"""
    if not iracing or not iracing_viz:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    await interaction.response.defer()

    try:
        # Get series list
        all_series = await iracing.get_current_series()
        if not all_series:
            await interaction.followup.send("❌ Failed to retrieve series data")
            return

        # Find series
        series_match = None
        for s in all_series:
            if series_name.lower() in s.get('series_name', '').lower():
                series_match = s
                break

        if not series_match:
            await interaction.followup.send(f"❌ Series not found: '{series_name}'")
            return

        series_id = series_match.get('series_id')
        series_full_name = series_match.get('series_name')
        season_id = series_match.get('season_id') if not season else season_string_to_id(season)

        # Determine week (current week if not specified)
        if week is None:
            week = series_match.get('race_week_num', 0)

        # Get meta analysis (with track filter if specified)
        track_id_filter = None
        if track:
            tracks = await iracing.get_all_tracks()
            for t in tracks:
                if track.lower() in t.get('track_name', '').lower():
                    track_id_filter = t.get('track_id')
                    break

        # Get meta stats
        meta_stats = await iracing.get_meta_for_series(
            series_id,
            season_id,
            week,
            track_id=track_id_filter
        )

        if not meta_stats or 'cars' not in meta_stats or len(meta_stats['cars']) == 0:
            await interaction.followup.send(f"❌ No meta data available for {series_full_name}")
            return

        cars = meta_stats['cars']

        # Calculate win rates and podium rates
        car_data = []
        for car in cars:
            total_races = car.get('total_races', 0)
            wins = car.get('wins', 0)
            podiums = car.get('podiums', 0)

            if total_races > 0:
                win_rate = (wins / total_races) * 100
                podium_rate = (podiums / total_races) * 100

                car_data.append({
                    'car_name': car.get('car_name', 'Unknown'),
                    'wins': wins,
                    'races': total_races,
                    'win_rate': win_rate,
                    'podium_rate': podium_rate
                })

        if len(car_data) == 0:
            await interaction.followup.send("❌ Not enough data to calculate win rates")
            return

        # Generate chart
        track_name = meta_stats.get('track_name') if track_id_filter else None
        image_buffer = iracing_viz.create_win_rate_chart(series_full_name, car_data, track_name)

        # Send as Discord file attachment
        file = discord.File(fp=image_buffer, filename=f"win_rate_{series_id}.png")

        embed = discord.Embed(
            title=f"📊 Win Rate Analysis",
            description=f"{series_full_name}\nWeek {week + 1}",
            color=discord.Color.gold()
        )
        embed.add_field(name="Total Cars Analyzed", value=str(len(car_data)), inline=True)
        embed.add_field(name="Total Races", value=str(sum(c['races'] for c in car_data)), inline=True)

        await interaction.followup.send(embed=embed, file=file)

    except Exception as e:
        await interaction.followup.send(f"❌ Error generating win rate analysis: {str(e)}")
        print(f"❌ Win rate error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_compare_drivers", description="Compare two drivers side-by-side")
@app_commands.describe(
    driver1="First driver (name or customer ID)",
    driver2="Second driver (name or customer ID)",
    category="License category to compare (oval/sports_car_road/formula_car_road/dirt_oval/dirt_road)"
)
@app_commands.autocomplete(category=category_autocomplete)
async def iracing_compare_drivers(interaction: discord.Interaction, driver1: str, driver2: str, category: str = "sports_car_road"):
    """Compare two drivers side-by-side"""
    if not iracing or not iracing_viz:
        await interaction.response.send_message("❌ iRacing integration is not configured")
        return

    await interaction.response.defer()

    try:
        # Helper to resolve driver name or ID to customer ID
        async def resolve_driver(input_str: str) -> tuple:
            """Returns (cust_id, display_name) or (None, None)"""
            # Try as customer ID first
            if input_str.strip().isdigit():
                cust_id = int(input_str.strip())
                profile = await iracing.get_driver_profile(cust_id)
                if profile:
                    return cust_id, profile.get('display_name', f'Driver {cust_id}')
                return None, None

            # Search by name
            results = await iracing.search_driver(input_str)
            if results and len(results) > 0:
                return results[0].get('cust_id'), results[0].get('display_name', input_str)
            return None, None

        # Get both drivers
        cust_id1, name1 = await resolve_driver(driver1)
        if not cust_id1:
            await interaction.followup.send(f"❌ Driver not found: '{driver1}'")
            return

        cust_id2, name2 = await resolve_driver(driver2)
        if not cust_id2:
            await interaction.followup.send(f"❌ Driver not found: '{driver2}'")
            return

        # Get full profiles
        profile1 = await iracing.get_driver_profile(cust_id1)
        profile2 = await iracing.get_driver_profile(cust_id2)

        if not profile1 or not profile2:
            await interaction.followup.send("❌ Failed to retrieve profile data")
            return

        # Get career stats
        stats1 = await iracing.get_driver_career_stats(cust_id1)
        stats2 = await iracing.get_driver_career_stats(cust_id2)

        print(f"📊 Career stats for {name1}: {len(stats1.get('stats', [])) if stats1 else 0} stat entries")
        print(f"📊 Career stats for {name2}: {len(stats2.get('stats', [])) if stats2 else 0} stat entries")

        # Build comparison data
        def build_data(profile, stats_data, name):
            stats_summary = {
                'starts': 0,
                'wins': 0,
                'top3': 0,
                'top5': 0,
                'poles': 0,
                'avg_finish': 0,
                'avg_incidents': 0,
                'win_rate': 0
            }

            if stats_data and 'stats' in stats_data and len(stats_data['stats']) > 0:
                all_stats = stats_data['stats']

                # Debug: Show what categories are in stats
                print(f"   Stats for {name}: {len(all_stats)} categories")
                for s in all_stats:
                    print(f"      Category {s.get('category_id', 'N/A')}: starts={s.get('starts', 0)} "
                          f"wins={s.get('wins', 0)} category={s.get('category', 'N/A')}")

                total_starts = sum(s.get('starts', 0) for s in all_stats)

                stats_summary = {
                    'starts': total_starts,
                    'wins': sum(s.get('wins', 0) for s in all_stats),
                    'top3': sum(s.get('top3', 0) for s in all_stats),
                    'top5': sum(s.get('top5', 0) for s in all_stats),
                    'poles': sum(s.get('poles', 0) for s in all_stats),
                    'avg_finish': sum(s.get('avg_finish', 0) for s in all_stats) / len(all_stats) if len(all_stats) > 0 else 0,
                    'avg_incidents': sum(s.get('avg_incidents', 0) for s in all_stats) / len(all_stats) if len(all_stats) > 0 else 0,
                    'win_rate': (sum(s.get('wins', 0) for s in all_stats) / total_starts * 100) if total_starts > 0 else 0
                }

            # Map license keys to match visualization expectations
            # Licenses is a list, need to convert to dict by category
            licenses_mapped = {}

            # Category ID to name mapping (based on iRacing API)
            # 1=Oval, 3=Dirt Road, 4=Dirt Oval
            # 5=Sports Car Road, 6=Formula Car Road
            # Note: Category 2 was removed - iRacing uses 5 & 6 for road racing categories
            category_id_to_name = {
                1: 'oval',
                3: 'dirt_road',
                4: 'dirt_oval',
                5: 'sports_car_road',  # Sports Car Road
                6: 'formula_car_road'  # Formula Car Road
            }

            licenses_list = profile.get('licenses', [])
            if isinstance(licenses_list, list):
                for lic_data in licenses_list:
                    # Get category identifier
                    cat_id = lic_data.get('category_id', lic_data.get('category'))
                    cat_name = category_id_to_name.get(cat_id, f'unknown_{cat_id}')

                    # Store both iRating and TT Rating separately
                    irating = lic_data.get('irating', 0)
                    tt_rating = lic_data.get('tt_rating', 0)

                    licenses_mapped[cat_name] = {
                        'irating': irating,
                        'tt_rating': tt_rating,
                        'safety_rating': lic_data.get('safety_rating', 0.0),
                        'license_class': lic_data.get('group_name', 'R')  # Use group_name (e.g., "Rookie", "Class A")
                    }

                    print(f"   License: {cat_name} - iR:{irating} ttR:{tt_rating} "
                          f"SR:{lic_data.get('safety_rating')} class:{lic_data.get('group_name', 'N/A')}")

            return {
                'name': name,
                'licenses': licenses_mapped,
                'stats': stats_summary
            }

        driver1_data = build_data(profile1, stats1, name1)
        driver2_data = build_data(profile2, stats2, name2)

        # Generate comparison chart
        image_buffer = iracing_viz.create_driver_comparison(driver1_data, driver2_data, category)
        file = discord.File(fp=image_buffer, filename="comparison.png")

        await interaction.followup.send(file=file)

    except Exception as e:
        await interaction.followup.send(f"❌ Error comparing drivers: {str(e)}")
        print(f"❌ Compare drivers error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_series_popularity", description="View most popular series by participation")
@app_commands.describe(
    time_range="Time period for popularity analysis"
)
@app_commands.choices(time_range=[
    app_commands.Choice(name="This Season", value="season"),
    app_commands.Choice(name="This Week", value="weekly"),
    app_commands.Choice(name="This Year", value="yearly"),
    app_commands.Choice(name="All Seasons", value="all_time")
])
async def iracing_series_popularity(interaction: discord.Interaction, time_range: str = "season"):
    """Show series popularity rankings based on driver participation"""
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration not configured")
        return

    await interaction.response.defer()

    try:
        # Get current time info
        now = datetime.now(timezone.utc)
        current_year = now.year
        current_quarter = (now.month - 1) // 3 + 1

        # Check if we have enough historical data for this time range
        availability_info = None
        if db:
            availability_info = db.get_data_availability_info(current_year, current_quarter)

        # Determine if we can show this time range
        can_show = True
        warning_message = None

        if availability_info and time_range != "season":
            quarter_days = availability_info.get('quarter_days', 0)
            total_days = availability_info.get('total_days', 0)

            if time_range == "yearly" and total_days < 30:
                can_show = False
                warning_message = (
                    f"📊 **Historical Data Not Yet Available**\n\n"
                    f"Yearly statistics require at least 30 days of data collection. "
                    f"Currently collected: **{total_days} days**\n\n"
                    f"The bot is collecting participation data daily. Check back in **{30 - total_days} days** "
                    f"to see yearly trends!\n\n"
                    f"*Showing current season data instead:*"
                )
                time_range = "season"  # Fall back to season
            elif time_range == "all_time" and total_days < 90:
                can_show = False
                warning_message = (
                    f"📊 **Historical Data Not Yet Available**\n\n"
                    f"All-time statistics require at least 90 days of data collection. "
                    f"Currently collected: **{total_days} days**\n\n"
                    f"The bot is collecting participation data daily. Check back in **{90 - total_days} days** "
                    f"to see all-time trends!\n\n"
                    f"*Showing current season data instead:*"
                )
                time_range = "season"

        # Check cache first
        if time_range in iracing_popularity_cache:
            cache_entry = iracing_popularity_cache[time_range]
            sorted_series = cache_entry['data']
            cache_age = (datetime.now() - cache_entry['timestamp']).total_seconds() / 3600
            print(f"📊 Using cached {time_range} popularity data (age: {cache_age:.1f} hours)")
        else:
            # Compute if not cached
            print(f"📊 Computing {time_range} popularity (not in cache)")
            sorted_series = await compute_series_popularity(time_range)
            if sorted_series:
                iracing_popularity_cache[time_range] = {
                    'data': sorted_series,
                    'timestamp': datetime.now()
                }

        # Check if we have data
        if not sorted_series:
            await interaction.followup.send("❌ No participation data available")
            return

        print(f"📈 Top {len(sorted_series)} series by participation:")
        for name, count in sorted_series:
            print(f"  {name}: {count:,} drivers")

        # Create visualization
        time_range_names = {
            "season": "This Season",
            "weekly": "This Week",
            "yearly": "This Year",
            "all_time": "All Seasons"
        }

        image_buffer = iracing_viz.create_popularity_chart(
            sorted_series,
            time_range_names.get(time_range, "This Season")
        )

        file = discord.File(fp=image_buffer, filename="series_popularity.png")

        # Send with warning message if applicable
        if warning_message:
            await interaction.followup.send(content=warning_message, file=file)
        else:
            await interaction.followup.send(file=file)

    except Exception as e:
        await interaction.followup.send(f"❌ Error: {str(e)}")
        print(f"❌ Popularity error: {e}")
        import traceback
        traceback.print_exc()

@bot.tree.command(name="iracing_timeslots", description="View race session times for a specific series")
@app_commands.describe(
    series="Series name to look up",
    week="Race week number (leave blank for current week)"
)
@app_commands.autocomplete(series=series_autocomplete)
async def iracing_timeslots(interaction: discord.Interaction, series: str, week: int = None):
    """
    Show race session start times for a specific series and week.

    For series with infrequent races (like Nurburgring Endurance), this extracts
    scheduled times from race_time_descriptors since the race_guide API only
    returns sessions starting in the next 24-48 hours.

    TODO: Optimize by caching season schedule data (TTL: 1 hour) to reduce
    redundant API calls. Currently makes 3-4 API calls per invocation.
    """
    if not iracing:
        await interaction.response.send_message("❌ iRacing integration is not configured on this bot")
        return

    await interaction.response.defer()

    try:
        # Get all series to find the matching one
        # TODO: Cache this or add get_season_by_id() to avoid fetching all 147 seasons
        all_series = await iracing.get_current_series()
        if not all_series:
            await interaction.followup.send("❌ Failed to retrieve series data")
            return

        # Find matching series
        series_match = None
        for s in all_series:
            if series.lower() in s.get('series_name', '').lower():
                series_match = s
                break

        if not series_match:
            await interaction.followup.send(f"❌ Series not found: '{series}'")
            return

        series_id = series_match.get('series_id')
        series_name = series_match.get('series_name')
        season_id = series_match.get('season_id')

        print(f"🕐 Race times request: series_id={series_id}, season_id={season_id}, week={week}")

        # Get race times for this series
        sessions = await iracing.get_race_times(series_id, season_id, week)

        # Get track name and week info from schedule
        schedule = await iracing.get_series_schedule(series_id, season_id)

        # Get current week - use parameter, or first session week, or current week from series
        client = await iracing._get_client()
        all_seasons = await client.get_series_seasons()
        season_data = None
        for s in all_seasons:
            if s.get('season_id') == season_id:
                season_data = s
                break

        current_week = week
        if not current_week and sessions:
            current_week = sessions[0].get('race_week_num')
        elif not current_week and season_data:
            current_week = season_data.get('race_week', 0)

        track_name = "Unknown Track"
        if schedule and current_week is not None:
            for week_entry in schedule:
                if week_entry.get('race_week_num') == current_week:
                    track_name = week_entry.get('track_name', 'Unknown Track')
                    break

        # If no upcoming sessions found, try to get exact times from schedule data
        if not sessions:
            # Look for session times in the schedule data
            week_schedule = None
            if schedule and current_week is not None:
                for week_entry in schedule:
                    if week_entry.get('race_week_num') == current_week:
                        week_schedule = week_entry
                        break

            # Extract session times from race_time_descriptors
            # Note: There may be multiple descriptors for different session types
            if week_schedule:
                race_time_descriptors = week_schedule.get('race_time_descriptors', [])

                if race_time_descriptors:
                    # Iterate through ALL descriptors (not just first one)
                    # Some series may have multiple session types or time slots
                    sessions = []
                    for descriptor in race_time_descriptors:
                        session_times_list = descriptor.get('session_times', [])

                        for time_str in session_times_list:
                            sessions.append({
                                'start_time': time_str,
                                'series_id': series_id,
                                'race_week_num': current_week
                            })

                    if sessions:
                        print(f"📅 Using scheduled session times from race_time_descriptors: {len(sessions)} sessions")

            # Final fallback: show recurring pattern if we couldn't find exact times
            if not sessions:
                schedule_desc = season_data.get('schedule_description', '') if season_data else ''

                if schedule_desc:
                    embed = discord.Embed(
                        title=f"🏁 {series_name}",
                        description=f"**Week {current_week}** • {track_name}",
                        color=discord.Color.orange()
                    )

                    embed.add_field(
                        name="📅 Recurring Schedule",
                        value=schedule_desc,
                        inline=False
                    )

                    embed.add_field(
                        name="ℹ️ Note",
                        value="No live sessions in the next 24-48 hours. This series follows a recurring schedule as shown above.",
                        inline=False
                    )

                    embed.set_footer(text="Times are in GMT • Check iRacing for exact session times")

                    await interaction.followup.send(embed=embed)
                    return
                else:
                    # Provide more informative error message
                    error_msg = (
                        f"❌ **No session times available for {series_name}**\n\n"
                        f"This can happen if:\n"
                        f"• No sessions are scheduled in the next 24-48 hours\n"
                        f"• Schedule data is unavailable for week {current_week}\n"
                        f"• The series is not currently active\n\n"
                        f"Try checking iRacing.com directly or contact support if you believe this is an error."
                    )
                    await interaction.followup.send(error_msg)
                    return

        # Prepare session data for visualization
        session_data = []
        for session in sessions[:50]:  # Limit to 50 sessions
            # Get session start time
            start_time_str = session.get('start_time') or session.get('session_start_time')
            if not start_time_str:
                continue

            try:
                # Parse the time
                if isinstance(start_time_str, str):
                    start_time = datetime.fromisoformat(start_time_str.replace('Z', '+00:00'))
                else:
                    start_time = datetime.fromtimestamp(start_time_str, tz=timezone.utc)

                timestamp = int(start_time.timestamp())

                session_data.append({
                    'start_time': start_time_str,
                    'timestamp': timestamp
                })

            except Exception as e:
                print(f"⚠️ Error parsing session time: {e}")
                continue

        # Create visualization
        image_buffer = iracing_viz.create_timeslots_table(
            series_name=series_name,
            track_name=track_name,
            week_num=current_week,
            sessions=session_data
        )

        # Send as file attachment
        file = discord.File(fp=image_buffer, filename="iracing_timeslots.png")
        await interaction.followup.send(file=file)

    except Exception as e:
        await interaction.followup.send(f"❌ Error: {str(e)}")
        print(f"❌ Race times error: {e}")
        import traceback
        traceback.print_exc()

# ===== Team Management Commands =====
# TODO: Extract team commands from iracing_team_commands.py

# ===== Main Entry Point =====

if __name__ == "__main__":
    token = os.getenv('DISCORD_TOKEN')
    if not token:
        print("❌ No DISCORD_TOKEN found in environment variables!")
        exit(1)

    print("🚀 Starting iRacing Discord Bot...")
    bot.run(token)
