#!/bin/bash

PROJECT_DIR="$(pwd)"
PYTHON_EXEC="$(which python3)"
mkdir -p "$HOME/Library/LaunchAgents"

echo "Setting up launchd agents..."


# ==========================================
# 1. AI Options Scanner (3 PM on Weekdays)
# ==========================================
OPTIONS_PLIST_NAME="com.ai_trader.scanner.plist"
OPTIONS_PLIST_PATH="$HOME/Library/LaunchAgents/$OPTIONS_PLIST_NAME"
OPTIONS_LOG="$PROJECT_DIR/ai_scanner.log"

cat <<EOF > "$OPTIONS_PLIST_PATH"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ai_trader.scanner</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/caffeinate</string>
        <string>-i</string>
        <string>$PYTHON_EXEC</string>
        <string>$PROJECT_DIR/ai_options_scanner.py</string>
        <string>--llm_model</string>
        <string>deepseek-r1:8b</string>
        <string>--ai_limit</string>
        <string>5</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>
    <key>StandardOutPath</key>
    <string>$OPTIONS_LOG</string>
    <key>StandardErrorPath</key>
    <string>$OPTIONS_LOG</string>
    <key>StartCalendarInterval</key>
    <array>
        <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>15</integer><key>Minute</key><integer>0</integer></dict>
    </array>
</dict>
</plist>
EOF

launchctl unload "$OPTIONS_PLIST_PATH" 2>/dev/null
launchctl load "$OPTIONS_PLIST_PATH"
echo "✅ Scheduled ai_options_scanner.py for Weekdays at 3:00 PM."

# ==========================================
# 2. Pattern Scanner (10 AM on Weekdays)
# ==========================================
PATTERN_PLIST_NAME="com.ai_trader.pattern_scanner.plist"
PATTERN_PLIST_PATH="$HOME/Library/LaunchAgents/$PATTERN_PLIST_NAME"
PATTERN_LOG="$PROJECT_DIR/pattern_scanner.log"

cat <<EOF > "$PATTERN_PLIST_PATH"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ai_trader.pattern_scanner</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON_EXEC</string>
        <string>$PROJECT_DIR/pattern_scanner.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>
    <key>StandardOutPath</key>
    <string>$PATTERN_LOG</string>
    <key>StandardErrorPath</key>
    <string>$PATTERN_LOG</string>
    <key>StartCalendarInterval</key>
    <array>
EOF

# Add schedule block for Monday to Friday (1 to 5) at 10:00 AM (Hour 10)
for day in {1..5}; do
    echo "        <dict><key>Weekday</key><integer>$day</integer><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>" >> "$PATTERN_PLIST_PATH"
done

cat <<EOF >> "$PATTERN_PLIST_PATH"
    </array>
</dict>
</plist>
EOF

launchctl unload "$PATTERN_PLIST_PATH" 2>/dev/null
launchctl load "$PATTERN_PLIST_PATH"
echo "✅ Scheduled pattern_scanner.py for Weekdays at 10:00 AM."

# ==========================================
# 3. Backtest 31-Min Evaluator (11:00 AM on Weekdays)
# ==========================================
BACKTEST_PLIST_NAME="com.ai_trader.backtest_31m.plist"
BACKTEST_PLIST_PATH="$HOME/Library/LaunchAgents/$BACKTEST_PLIST_NAME"
BACKTEST_LOG="$PROJECT_DIR/backtest_31m.log"

cat <<EOF > "$BACKTEST_PLIST_PATH"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ai_trader.backtest_31m</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON_EXEC</string>
        <string>$PROJECT_DIR/backtest_31m.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>
    <key>StandardOutPath</key>
    <string>$BACKTEST_LOG</string>
    <key>StandardErrorPath</key>
    <string>$BACKTEST_LOG</string>
    <key>StartCalendarInterval</key>
    <array>
EOF

# Add schedule block for Monday to Friday (1-5) at 11:00 AM (Hour 11)
for day in {1..5}; do
    echo "        <dict><key>Weekday</key><integer>$day</integer><key>Hour</key><integer>11</integer><key>Minute</key><integer>0</integer></dict>" >> "$BACKTEST_PLIST_PATH"
done

cat <<EOF >> "$BACKTEST_PLIST_PATH"
    </array>
</dict>
</plist>
EOF

launchctl unload "$BACKTEST_PLIST_PATH" 2>/dev/null
launchctl load "$BACKTEST_PLIST_PATH"
echo "✅ Scheduled backtest_31m.py for Weekdays at 11:00 AM."

# ==========================================
# 4. Daily Profit Summary (5 PM every day)
# ==========================================
DAILY_PLIST_NAME="com.ai_trader.daily_profit.plist"
DAILY_PLIST_PATH="$HOME/Library/LaunchAgents/$DAILY_PLIST_NAME"
DAILY_LOG="$PROJECT_DIR/daily_profit.log"

cat <<EOF > "$DAILY_PLIST_PATH"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ai_trader.daily_profit</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON_EXEC</string>
        <string>$PROJECT_DIR/daily_profit_summary.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>
    <key>StandardOutPath</key>
    <string>$DAILY_LOG</string>
    <key>StandardErrorPath</key>
    <string>$DAILY_LOG</string>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key><integer>17</integer>
        <key>Minute</key><integer>0</integer>
    </dict>
</dict>
</plist>
EOF

launchctl unload "$DAILY_PLIST_PATH" 2>/dev/null || true
launchctl load "$DAILY_PLIST_PATH"
echo "✅ Scheduled daily_profit_summary.py for every day at 5:00 PM."



echo ""
echo "All done! Both scripts will now run automatically in the background."
