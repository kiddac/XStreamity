#!/bin/sh

if command -v python > /dev/null 2>&1; then
    py="python"
elif command -v python3 > /dev/null 2>&1; then
    py="python3"
else
    echo "Python not found"
    exit 1
fi

pyv="$($py -V 2>&1)"
echo "$pyv"
echo "Checking Dependencies"
echo ""
echo "updating feeds"

if [ -d /etc/opkg ]; then
    installer="opkg install"
    opkg update
else
    installer="apt-get -y install"
    apt-get update
fi

echo ""

if [ "${pyv#Python 3}" != "$pyv" ]; then
    prefix="python3"
else
    prefix="python"
fi

echo "checking $prefix-requests"

if $py -c "import requests" > /dev/null 2>&1; then
    echo "Requests library already installed"
else
    $installer "$prefix-requests"
fi

echo ""
echo "checking $prefix-multiprocessing"

if $py -c "from multiprocessing.pool import ThreadPool" > /dev/null 2>&1; then
    echo "Multiprocessing library already installed"
else
    $installer "$prefix-multiprocessing"
fi

echo ""

if [ "$prefix" = "python" ]; then
    echo "checking PIL modules"

    if $py -c "import PIL" > /dev/null 2>&1; then
        echo "PIL library already installed"
    else
        $installer python-image
        $installer python-imaging
    fi

    echo ""
fi

echo "checking $prefix-six"

if $py -c "import six" > /dev/null 2>&1; then
    echo "Six library already installed"
else
    $installer "$prefix-six"
fi

echo ""

exit 0
