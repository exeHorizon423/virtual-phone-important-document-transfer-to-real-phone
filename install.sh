#!/data/data/com.termux/files/usr/bin/bash

# Colors
GREEN='\033[1;32m'
RED='\033[1;31m'
YELLOW='\033[1;33m'
CYAN='\033[1;36m'
RESET='\033[0m'

# Clear terminal
clear

echo -e "${CYAN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo " VIRTUAL PHONE IMPORTANT DOCUMENT"
echo "      TRANSFER TO REAL PHONE"
echo "          INSTALLER"
echo -e "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"

# Storage permission
echo -e "${YELLOW}PLEASE WAIT... Storage access${RESET}"
termux-setup-storage

if [ ! -r "$HOME/storage/shared" ]; then
    echo -e "${RED}[ FAILED ] Storage permission${RESET}"
    exit 1
fi

echo -e "${GREEN}[ SUCCESSFUL ] Storage access${RESET}"

# Wake lock
echo -e "${YELLOW}PLEASE WAIT... Enabling Wake Lock${RESET}"

if termux-wake-lock; then
    echo -e "${GREEN}[ SUCCESSFUL ] Wake Lock${RESET}"
else
    echo -e "${RED}[ FAILED ] Wake Lock${RESET}"
    exit 1
fi

# Live timer installation function
step() {
    NAME="$1"
    shift

    echo -e "${YELLOW}PLEASE WAIT... $NAME${RESET}"

    "$@" > "$HOME/install.log" 2>&1 &
    PID=$!
    START=$SECONDS

    while kill -0 "$PID" 2>/dev/null; do
        ELAPSED=$((SECONDS - START))
        printf "\r${CYAN}Time: %02d:%02d${RESET}   " \
            $((ELAPSED / 60)) $((ELAPSED % 60))
        sleep 1
    done

    wait "$PID"
    RESULT=$?
    ELAPSED=$((SECONDS - START))
    printf "\r"

    if [ "$RESULT" -eq 0 ]; then
        echo -e "${GREEN}[ SUCCESSFUL ] $NAME (${ELAPSED}s)${RESET}"
    else
        echo -e "${RED}[ FAILED ] $NAME (${ELAPSED}s)${RESET}"
        tail -n 10 "$HOME/install.log"
        exit 1
    fi
}

# Install dependencies
step "Installing dependencies" \
    pkg install -y python git curl cloudflared tmux termux-api

# Install Python libraries
step "Installing Flask and Waitress" \
    python -m pip install -q flask waitress

# Check GitHub repository
check_repository() {
    echo
    echo -e "${YELLOW}PLEASE WAIT... Checking GitHub repository${RESET}"

    REPO_PATH="${GIT_REPO_URL#https://github.com/}"
    REPO_PATH="${REPO_PATH%.git}"
    REPO_PATH="${REPO_PATH%/}"

    if [[ ! "$REPO_PATH" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
        echo -e "${RED}[ FAILED ] Invalid GitHub URL${RESET}"
        exit 1
    fi

    API_URL="https://api.github.com/repos/$REPO_PATH"

    HTTP_CODE=$(curl -sSL \
        --connect-timeout 10 \
        --max-time 20 \
        -o /dev/null \
        -w "%{http_code}" \
        "$API_URL")

    if [ "$HTTP_CODE" = "200" ]; then
        echo -e "${GREEN}[ SUCCESSFUL ] REPOSITORY EXISTS${RESET}"

    elif [ "$HTTP_CODE" = "404" ]; then
        echo -e "${RED}[ FAILED ] 404 - REPOSITORY DO NOT EXIST${RESET}"
        exit 1

    else
        echo -e "${RED}[ FAILED ] GitHub verification error: HTTP $HTTP_CODE${RESET}"
        echo -e "${YELLOW}Check internet connection or try again.${RESET}"
        exit 1
    fi
}

# Download repository and launch
start_app() {
    check_repository

    mkdir -p "$HOME/transfer" || exit 1
    cd "$HOME/transfer" || exit 1

    rm -rf app

    step "Downloading GitHub repository" \
        git clone --depth 1 "$GIT_REPO_URL" app

    if [ ! -f "app/$FILE" ]; then
        echo -e "${RED}[ FAILED ] File not found: $FILE${RESET}"
        exit 1
    fi

    echo
    echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "          INSTALLATION COMPLETE"
    echo -e "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"

    cd app || exit 1

    echo -e "${CYAN}Starting application...${RESET}"
    python "$FILE"
}

# ----- CHANGE ONLY THESE -----
GIT_REPO_URL="https://github.com/exeHorizon423/virtual-phone-important-document-transfer-to-real-phone.git"
FILE="transfer.py"

start_app