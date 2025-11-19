# iRacing Reporting Discord Bot

A specialized Discord bot for iRacing statistics, race schedules, driver profiles, team management, and comprehensive racing analytics.

## Features

### 🏁 Driver Statistics & Profiles
- **Driver Profiles** - View comprehensive iRacing stats including iRating, Safety Rating, and career highlights
- **Race Results** - Check recent race results with detailed performance metrics
- **Driver Comparisons** - Side-by-side comparison of two drivers
- **Server Leaderboards** - iRating rankings for your Discord server

### 📅 Schedule & Planning
- **Race Schedules** - View series schedules by week or full season
- **Session Times** - Find available race time slots for any series
- **Series Popularity** - See which series have the most participation

### 📊 Advanced Analytics
- **Meta Analysis** - Performance data by car/track combinations
- **Win Rate Analysis** - Car performance statistics for series
- **Season Schedules** - Complete season overview with all tracks

### 👥 Team Management
- **Team Creation** - Create and manage racing teams
- **Event Scheduling** - Schedule practices, races, and endurance events
- **Driver Availability** - Track who's available for team events
- **Stint Planning** - Plan driver rotations for endurance races

## Installation

### Prerequisites
- Docker & Docker Compose
- Discord Bot Token ([Create one here](https://discord.com/developers/applications))
- iRacing Account

### Quick Start

1. **Clone the repository**
   ```bash
   git clone https://github.com/yourusername/iracing-discord-bot.git
   cd iracing-discord-bot
   ```

2. **Configure environment**
   ```bash
   cp .env.example .env
   # Edit .env with your credentials
   ```

3. **Start the bot**
   ```bash
   docker-compose up -d
   ```

4. **View logs**
   ```bash
   docker-compose logs -f bot
   ```

## Configuration

Edit `.env` with your credentials:

```env
DISCORD_TOKEN=your_discord_bot_token
IRACING_USERNAME=your_email@example.com
IRACING_PASSWORD=your_password
POSTGRES_PASSWORD=secure_db_password
```

## Available Commands

### Account Management
- `/iracing_link` - Link your Discord account to your iRacing account

### Driver Stats
- `/iracing_profile [driver]` - View driver profile and statistics
- `/iracing_results [driver]` - View recent race results
- `/iracing_compare_drivers <driver1> <driver2>` - Compare two drivers
- `/iracing_server_leaderboard` - Server iRating leaderboard

### Schedules
- `/iracing_schedule <series> [week]` - View series race schedule
- `/iracing_season_schedule <series>` - View full season schedule
- `/iracing_timeslots <series>` - View available race session times

### Analytics
- `/iracing_meta <series> [week]` - Meta analysis for series/track
- `/iracing_win_rate <series> [week]` - Win rate by car
- `/iracing_series_popularity` - Most popular series

### Team Management
- `/team create <name>` - Create a new team
- `/team add <member>` - Add member to team
- `/team schedule <event>` - Schedule team event
- *...and more team commands*

## Architecture

```
┌──────────────────┐
│   Discord Bot    │
│   Python 3.11    │
└────────┬─────────┘
         │
    ┌────┴────┬──────────┐
    │         │          │
┌───▼────┐ ┌─▼──────┐ ┌─▼────────┐
│Postgres│ │ Backup │ │ iRacing  │
│   DB   │ │Service │ │   API    │
└────────┘ └────────┘ └──────────┘
```

## Resource Requirements

- **Minimum**: 1GB RAM, 5GB Disk
- **Recommended**: 2GB RAM, 10GB Disk
- **CPU**: 0.5-1.0 core

## Database

PostgreSQL database with the following tables:
- `iracing_links` - Discord to iRacing account mappings
- `iracing_meta_cache` - Cached meta analysis data
- `iracing_history_cache` - Cached driver history
- `iracing_teams` - Team definitions
- `iracing_team_members` - Team membership
- `iracing_team_events` - Scheduled events
- Additional team management tables

## Development

### Project Structure
```
iracing-discord-bot/
├── bot/
│   ├── main.py              # Main bot file with commands
│   ├── database.py          # Database utilities
│   ├── iracing_client.py    # iRacing API client
│   ├── iracing_viz.py       # Visualization system
│   ├── iracing_graphics.py  # Graphics utilities
│   └── features/            # Feature modules
├── sql/
│   └── init.sql             # Database schema
├── docker-compose.yml       # Container orchestration
└── README.md
```

### Running in Development
```bash
# View logs in real-time
docker-compose logs -f bot

# Restart bot after code changes
docker-compose restart bot

# Access database
docker-compose exec postgres psql -U botuser -d iracing_bot

# Run database backup manually
docker-compose exec postgres-backup /backup.sh
```

## Security

- Never commit `.env` file to version control
- Use strong, unique passwords for database
- Rotate credentials if accidentally exposed
- Set restrictive file permissions: `chmod 600 .env`
- Keep dependencies updated

## Troubleshooting

### Bot won't start
- Check Discord token is valid
- Verify iRacing credentials
- Check logs: `docker-compose logs bot`

### Database connection errors
- Ensure postgres container is healthy: `docker-compose ps`
- Verify database password matches in `.env`

### iRacing API errors
- Check iRacing credentials are correct
- Verify iRacing account is active
- API may be temporarily down

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Test thoroughly
5. Submit a pull request

## License

MIT License - See LICENSE file for details

## Credits

Built with:
- [Discord.py](https://discordpy.readthedocs.io/) - Discord bot framework
- [PostgreSQL](https://www.postgresql.org/) - Database
- [matplotlib](https://matplotlib.org/) - Data visualization
- [pandas](https://pandas.pydata.org/) - Data analysis

## Support

- GitHub Issues: [Report bugs or request features](https://github.com/yourusername/iracing-discord-bot/issues)
- iRacing Forums: Share your bot setup

---

**Note**: This bot requires an active iRacing subscription and uses the unofficial iRacing API. Use responsibly and respect iRacing's terms of service.
