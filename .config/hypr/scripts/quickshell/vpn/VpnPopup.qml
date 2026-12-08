import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import QtCore
import Quickshell
import Quickshell.Io
import "../"

Item {
    id: root
    property var notifModel
    property var liveNotifs
    property real layoutWidth: width
    property real layoutHeight: height
    focus: true
    Scaler { id: scaler; currentWidth: Screen.width }
    function s(v) { return scaler.s(v) }
    MatugenColors { id: theme }
    Settings { id: saved; location: "file://" + Quickshell.env("HOME") + "/.config/quickshell-vpn-addresses.ini"; category: "QS_VpnAddresses"; property string addresses: "[]" }
    ListModel { id: addresses }
    property string message: ""
    property double revision: Date.now() * 1000
    property bool serviceActive: false
    property bool serviceAvailable: false
    property bool vpnReady: false
    property string setupError: ""
    Process {
        id: chooseConfig
        command: ["/usr/bin/zenity", "--file-selection", "--title=Выберите конфигурацию AmneziaWG", "--file-filter=Конфигурации VPN | *.conf"]
        stdout: StdioCollector { onStreamFinished: { if (this.text.trim()) configPath.text = this.text.trim() } }
        onExited: (code) => { if (code !== 0 && code !== 1) root.setupError = "Не удалось открыть выбор файла. Введите путь вручную." }
    }
    Process {
        id: installConfig
        command: ["/usr/bin/pkexec", "/usr/local/libexec/quickshell-vpn-setup", configPath.text.trim()]
        stderr: StdioCollector { onStreamFinished: root.setupError = this.text.trim() }
        onExited: (code) => {
            if (code === 0) {
                root.setupError = ""
                root.message = "Настройка завершена. Добавьте адреса и включите VPN на панели."
                if (!serviceStatus.running) serviceStatus.running = true
            } else if (!root.setupError) root.setupError = "Настройка отменена или не удалось запустить установщик."
        }
    }
    Process {
        id: vpnStatus
        command: ["/usr/bin/ip", "-brief", "link", "show", "awg0"]
        stdout: StdioCollector { onStreamFinished: root.vpnReady = this.text.indexOf("<") >= 0 && this.text.indexOf("UP") >= 0 }
        onExited: (exitCode) => { if (exitCode !== 0) root.vpnReady = false }
    }
    Timer { interval: 3000; running: true; repeat: true; triggeredOnStart: true; onTriggered: if (!vpnStatus.running) vpnStatus.running = true }
    Process {
        id: serviceStatus
        command: ["/usr/bin/systemctl", "show", "quickshell-vpn-split.service", "--property=LoadState", "--property=ActiveState"]
        stdout: StdioCollector {
            onStreamFinished: {
                root.serviceAvailable = this.text.indexOf("LoadState=loaded") >= 0
                root.serviceActive = this.text.indexOf("ActiveState=active") >= 0
            }
        }
    }
    Timer { interval: 3000; running: true; repeat: true; triggeredOnStart: true; onTriggered: if (!serviceStatus.running) serviceStatus.running = true }
    Component.onCompleted: {
        try {
            let items = JSON.parse(saved.addresses)
            if (Array.isArray(items)) for (let item of items) if (typeof item === "string") addresses.append({address: item})
        } catch (e) { message = "Не удалось прочитать список адресов" }
        root.save()
    }
    function save() {
        let list = []
        for (let i = 0; i < addresses.count; i++) list.push(addresses.get(i).address)
        saved.addresses = JSON.stringify(list)
        Quickshell.execDetached(["/usr/bin/python3", Quickshell.env("HOME") + "/.config/hypr/scripts/quickshell/vpn/vpn_split.py", "save", "--data", saved.addresses, "--revision", String(++revision)])
    }
    function addAddress() {
        let value = input.text.trim().toLowerCase().replace(/\.$/, "")
        if (!/^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(value)) {
            message = "Введите домен, например openai.com"; return
        }
        for (let i = 0; i < addresses.count; i++) if (addresses.get(i).address === value) {
            message = "Этот адрес уже добавлен"; return
        }
        addresses.append({address: value}); save(); input.text = ""; message = ""
    }
    Rectangle {
        anchors.fill: parent; radius: root.s(22); color: theme.base
        border.width: 1; border.color: theme.surface1
        ColumnLayout {
            anchors.fill: parent; anchors.margins: root.s(24); spacing: root.s(16)
            RowLayout {
                Layout.fillWidth: true; spacing: root.s(12)
                Rectangle {
                    width: root.s(46); height: width; radius: root.s(14); color: theme.surface1
                    Text { anchors.centerIn: parent; text: "󰦞"; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(23); color: theme.blue }
                }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: root.s(2)
                    Text { text: "VPN · адреса"; color: theme.text; font.family: "JetBrains Mono"; font.bold: true; font.pixelSize: root.s(19) }
                    Text { text: "Выборочная маршрутизация"; color: theme.subtext0; font.pixelSize: root.s(12) }
                }
                Rectangle {
                    radius: root.s(9); width: root.s(32); height: width; color: closeMouse.containsMouse ? theme.surface1 : theme.surface0
                    Text { anchors.centerIn: parent; text: "×"; color: theme.text; font.pixelSize: root.s(22) }
                    MouseArea { id: closeMouse; anchors.fill: parent; hoverEnabled: true; onClicked: Quickshell.execDetached(["bash", "-c", "~/.config/hypr/scripts/qs_manager.sh close"]) }
                }
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: notice.implicitHeight + root.s(24); radius: root.s(13); color: theme.surface0
                Text {
                    id: notice; anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; anchors.margins: root.s(14)
                    text: !root.serviceAvailable ? "СЛУЖБА НЕ УСТАНОВЛЕНА  ·  Список сохраняется, маршруты не меняются." : (root.serviceActive ? "СЛУЖБА ЗАПУЩЕНА  ·  Выборочная маршрутизация включается вместе с VPN." : (root.vpnReady ? "VPN ВКЛЮЧЁН  ·  Служба маршрутизации не запущена; проверьте настройки." : "VPN ВЫКЛЮЧЕН  ·  Служба запустится вместе с VPN." ))
                    color: root.serviceActive ? theme.green : theme.yellow; font.pixelSize: root.s(12); wrapMode: Text.Wrap
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: root.s(8); visible: !root.serviceAvailable
                Text { text: "НАСТРОЙКА AMNEZIAWG"; color: theme.subtext0; font.family: "JetBrains Mono"; font.bold: true; font.pixelSize: root.s(11) }
                Text { Layout.fillWidth: true; text: "Укажите файл .conf. Потребуется пароль администратора. DNS из файла не применяется."; color: theme.subtext0; font.pixelSize: root.s(12); wrapMode: Text.Wrap }
                RowLayout {
                    Layout.fillWidth: true; spacing: root.s(8)
                    Rectangle {
                        Layout.fillWidth: true; height: root.s(42); radius: root.s(10); color: theme.surface0
                        TextInput {
                            id: configPath; anchors.fill: parent; anchors.leftMargin: root.s(12); anchors.rightMargin: root.s(12); verticalAlignment: TextInput.AlignVCenter
                            color: theme.text; font.pixelSize: root.s(12); selectByMouse: true; clip: true
                            Text { anchors.verticalCenter: parent.verticalCenter; visible: !configPath.text && !configPath.activeFocus; text: "/путь/к/awg0.conf"; color: theme.overlay0; font.pixelSize: parent.font.pixelSize }
                        }
                    }
                    Button { text: "Обзор"; enabled: !installConfig.running; onClicked: { root.setupError = ""; chooseConfig.running = true } }
                    Button { text: installConfig.running ? "Настройка…" : "Настроить"; enabled: configPath.text.trim() !== "" && !installConfig.running; onClicked: { root.setupError = ""; installConfig.running = true } }
                }
                Text { Layout.fillWidth: true; visible: root.setupError !== ""; text: root.setupError; color: theme.red; font.pixelSize: root.s(12); wrapMode: Text.Wrap }
            }
            Text { text: "АДРЕСА ЧЕРЕЗ VPN"; color: theme.subtext0; font.family: "JetBrains Mono"; font.bold: true; font.pixelSize: root.s(11); font.letterSpacing: 1 }
            RowLayout {
                Layout.fillWidth: true; spacing: root.s(8)
                Rectangle {
                    Layout.fillWidth: true; height: root.s(46); radius: root.s(12); color: theme.surface0; border.width: input.activeFocus ? 1 : 0; border.color: theme.blue
                    TextInput {
                        id: input; anchors.fill: parent; anchors.leftMargin: root.s(14); anchors.rightMargin: root.s(14); verticalAlignment: TextInput.AlignVCenter
                        color: theme.text; font.pixelSize: root.s(14); selectByMouse: true; clip: true; onAccepted: root.addAddress()
                        Text { anchors.verticalCenter: parent.verticalCenter; visible: !input.text && !input.activeFocus; text: "example.com"; color: theme.overlay0; font.pixelSize: input.font.pixelSize }
                    }
                }
                Rectangle {
                    width: root.s(46); height: width; radius: root.s(12); color: addMouse.containsMouse ? Qt.lighter(theme.blue, 1.15) : theme.blue
                    Text { anchors.centerIn: parent; text: "+"; color: theme.base; font.pixelSize: root.s(26) }
                    MouseArea { id: addMouse; anchors.fill: parent; hoverEnabled: true; onClicked: root.addAddress() }
                }
            }
            Text { Layout.fillWidth: true; visible: root.message !== ""; text: root.message; color: theme.red; font.pixelSize: root.s(12); wrapMode: Text.Wrap }
            Item {
                Layout.fillWidth: true; Layout.fillHeight: true
                Text { anchors.centerIn: parent; visible: addresses.count === 0; text: "Список пока пуст\nДобавьте домен выше"; horizontalAlignment: Text.AlignHCenter; color: theme.overlay0; font.pixelSize: root.s(13); lineHeight: 1.5 }
                ListView {
                    anchors.fill: parent; clip: true; spacing: root.s(7); model: addresses
                    delegate: Rectangle {
                        required property int index
                        required property string address
                        width: ListView.view.width; height: root.s(48); radius: root.s(11); color: theme.surface0
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: root.s(14); anchors.rightMargin: root.s(8)
                            Text { text: "󰖟"; color: theme.blue; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(17) }
                            Text { Layout.fillWidth: true; text: address; color: theme.text; font.pixelSize: root.s(13); elide: Text.ElideRight }
                            Rectangle {
                                width: root.s(32); height: width; radius: root.s(8); color: removeMouse.containsMouse ? theme.surface2 : "transparent"
                                Text { anchors.centerIn: parent; text: "×"; color: theme.subtext0; font.pixelSize: root.s(20) }
                                MouseArea { id: removeMouse; anchors.fill: parent; hoverEnabled: true; onClicked: { addresses.remove(index); root.save() } }
                            }
                        }
                    }
                    ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                }
            }
            Rectangle { Layout.fillWidth: true; height: 1; color: theme.surface1 }
            Text { Layout.fillWidth: true; text: "IPv4: адреса сервисов могут совпадать. При ошибке восстанавливается обычный режим VPN."; color: theme.subtext0; font.pixelSize: root.s(11); wrapMode: Text.Wrap }
        }
    }
}
