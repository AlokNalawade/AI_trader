#!/bin/bash
# Move to the directory where this script is located
cd "$(dirname "$0")"

echo "========================================================"
echo "🤖 Starting AI Options Scanner..."
echo "========================================================"
echo ""

# Run the python script
/opt/anaconda3/bin/python3 ai_options_scanner.py

echo ""
echo "========================================================"
echo "Scan Complete!"
echo "========================================================"
