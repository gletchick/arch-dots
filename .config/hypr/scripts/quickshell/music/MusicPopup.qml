import QtQuick
import QtQuick.Window
import QtQuick.Effects
import QtQuick.Controls
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts
import QtQuick.Dialogs
import Quickshell
import Quickshell.Io
import "../"

Item {
    id: root
    Scaler { id: scaler; currentWidth: Screen.width; currentHeight: Screen.height }
    function s(value) { return scaler.s(value) }
    MatugenColors { id: theme }
    readonly property color base: theme.base
    readonly property color surface0: theme.surface0
    readonly property color surface1: theme.surface1
    readonly property color surface2: theme.surface2
    readonly property color textColor: theme.text
    readonly property color subtext: theme.subtext0
    readonly property color mauve: theme.mauve
    readonly property color blue: theme.blue
    property color accent: page === "playlists" ? theme.peach : page === "queue" ? theme.blue : page === "history" ? theme.green : theme.mauve
    readonly property color glass: "#0dffffff"
    readonly property color glassBorder: "#1affffff"
    property real introMain: 0
    property real introContent: 0
    property real orbitAngle: 0
    ParallelAnimation {
        running: true
        NumberAnimation { target: root; property: "introMain"; from: 0; to: 1; duration: 800; easing.type: Easing.OutExpo }
        SequentialAnimation {
            PauseAnimation { duration: 150 }
            NumberAnimation { target: root; property: "introContent"; from: 0; to: 1; duration: 700; easing.type: Easing.OutExpo }
        }
    }
    NumberAnimation on orbitAngle { from: 0; to: Math.PI * 2; duration: 90000; loops: Animation.Infinite; running: root.visible }
    Behavior on accent { ColorAnimation { duration: 400 } }
    property var state: ({tracks: [], playlists: [], history: [], queue: [], current: {}, index: -1,
        status: "Stopped", position: 0, duration: 0, volume: 0.8, mode: "sequential",
        account: {username: "", authenticated: false, device_name: ""},
        config: {server: "music.gletchick.com:443", tls: true, auto_download: true},
        sync: {busy: false, status: "", error: "", last_sync: 0, conflicts: [], downloads: []},
        error: "", equalizer: [0,0,0,0,0,0,0,0,0,0]})
    QtObject { id: uiState; property string page: "library" }
    property alias page: uiState.page
    property alias activeMode: uiState.page
    property string searchText: ""
    property string sortMode: "recent"
    property string selectedPlaylist: ""
    property bool registerMode: false
    property bool seeking: false
    property bool shouldRestartBridge: true
    readonly property var currentDownload: downloadFor(state.current ? state.current.id : "")
    readonly property bool waitingForAudio: !!(state.current && state.current.id && !state.current.available
        && currentDownload && !String(currentDownload.status || "").startsWith("Ошибка"))
    readonly property string downloadMessage: !currentDownload ? "" : currentDownload.total
        ? "Загрузка трека · " + Math.floor(Number(currentDownload.progress || 0) * 100) + "%"
        : "Ожидание загрузки аудиофайла…"
    readonly property string statusMessage: {
        let sync = state.sync || {}
        if (state.error && state.error !== sync.error) return state.error
        if (sync.error) return "Синхронизация: " + sync.error
        return sync.status || ""
    }
    function downloadFor(id) {
        let downloads = state.sync && state.sync.downloads ? state.sync.downloads : []
        return downloads.find(item => item.id === id) || null
    }
    onStateChanged: {
        let all = playlists()
        if (all.length && !all.some(p => p.id === selectedPlaylist))
            selectedPlaylist = all[0].id
        else if (!all.length)
            selectedPlaylist = ""
    }

    function tracks() { return Array.isArray(state.tracks) ? state.tracks : [] }
    function playlists() { return Array.isArray(state.playlists) ? state.playlists : [] }
    function queue() { return Array.isArray(state.queue) ? state.queue : [] }
    function imageUrl(path) {
        let value = String(path || "")
        if (!value) return ""
        return value.startsWith("file:") ? value : "file://" + value
    }
    function send(action, params) {
        bridge.write(JSON.stringify(Object.assign({action: action}, params || {})) + "\n")
    }
    function filteredTracks() {
        let q = searchText.trim().toLocaleLowerCase()
        let list = tracks().filter(t => !q || String(t.name || "").toLocaleLowerCase().includes(q)
            || String(t.artist || "").toLocaleLowerCase().includes(q)
            || String(t.album || "").toLocaleLowerCase().includes(q))
        if (sortMode === "title") list.sort((a,b) => String(a.name || "").localeCompare(String(b.name || "")))
        else if (sortMode === "artist") list.sort((a,b) => String(a.artist || "").localeCompare(String(b.artist || ""))
            || String(a.name || "").localeCompare(String(b.name || "")))
        return list
    }
    function selectedTracks() {
        let playlist = playlists().find(p => p.id === selectedPlaylist)
        if (!playlist) return []
        return (playlist.track_ids || []).map(id => tracks().find(t => t.id === id)).filter(t => !!t)
    }
    function formatTime(seconds) {
        let n = Math.max(0, Math.floor(Number(seconds) || 0))
        return Math.floor(n / 60).toString().padStart(2, "0") + ":" + (n % 60).toString().padStart(2, "0")
    }
    function playList(items, index) { if (items.length) send("play", {ids: items.map(t => t.id), index: index}) }

    function playRow(item, index) {
        if (page === "library") playList(filteredTracks(), index)
        else if (page === "queue") send("queue_jump", {index:index})
        else if (page === "playlists") playList(selectedTracks(), index)
        else {
            let track = tracks().find(t => t.id === item.track_id)
            if (track) playList([track], 0)
        }
    }

    component MusicButton: Basic.Button {
        id: control
        property bool standardDialogButton: false
        font.family: "JetBrains Mono"
        font.pixelSize: root.s(12)
        padding: root.s(10)
        contentItem: Text {
            text: control.standardDialogButton
                ? ({"OK":"ОК", "Cancel":"Отмена", "Close":"Закрыть", "Yes":"Да", "No":"Нет"}[control.text] || control.text)
                : control.text
            font: control.font
            color: !control.enabled ? root.subtext : control.down || control.highlighted ? theme.crust : root.textColor
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: Rectangle {
            radius: root.s(10)
            color: control.down || control.highlighted ? root.accent : control.hovered ? "#18ffffff" : root.glass
            border.width: 1
            border.color: control.highlighted || control.down ? root.accent : root.glassBorder
            Behavior on color { ColorAnimation { duration: 180 } }
        }
    }

    component MusicArtwork: Item {
        id: artwork
        property alias source: coverImage.source
        property real cornerRadius: root.s(10)
        readonly property bool ready: coverImage.status === Image.Ready
        Image {
            id: coverImage
            anchors.fill: parent
            sourceSize.width: Math.ceil(width * 2); sourceSize.height: Math.ceil(height * 2)
            fillMode: Image.PreserveAspectCrop
            visible: false
        }
        Rectangle {
            id: coverMask
            anchors.fill: parent
            radius: artwork.cornerRadius
            layer.enabled: true
            visible: false
        }
        MultiEffect {
            anchors.fill: parent
            source: coverImage
            maskEnabled: true
            maskSource: coverMask
            visible: artwork.ready
        }
    }

    component MusicLabel: Basic.Label {
        font.family: "JetBrains Mono"
        font.pixelSize: root.s(12)
        color: root.textColor
    }

    component MusicDialog: Basic.Dialog {
        id: control
        implicitWidth: root.s(400)
        padding: root.s(20)
        parent: root
        anchors.centerIn: parent
        modal: true
        header: MusicLabel {
            text: control.title
            font.pixelSize: root.s(16)
            font.bold: true
            padding: root.s(20)
            bottomPadding: root.s(12)
            elide: Text.ElideRight
        }
        footer: Basic.DialogButtonBox {
            standardButtons: control.standardButtons
            alignment: Qt.AlignRight
            spacing: root.s(8)
            leftPadding: root.s(20); rightPadding: root.s(20)
            topPadding: root.s(12); bottomPadding: root.s(20)
            delegate: MusicButton { standardDialogButton: true }
            background: Item { }
        }
        Overlay.modal: Rectangle { color: "#99000000" }
        background: Rectangle {
            radius: root.s(16)
            color: root.base
            border.color: root.glassBorder
            border.width: 1
        }
    }

    component MusicIcon: Item {
        id: icon
        property alias text: glyph.text
        property alias font: glyph.font
        property alias color: glyph.color
        implicitWidth: font.pixelSize
        implicitHeight: font.pixelSize
        TextMetrics { id: metrics; font: glyph.font; text: glyph.text; renderType: glyph.renderType }
        Text {
            id: glyph
            font.family: "Iosevka Nerd Font Propo"
            font.pixelSize: root.s(16)
            color: root.textColor
            // Nerd Font glyphs can extend beyond their advance; center the visible ink.
            x: (icon.width - metrics.tightBoundingRect.width) / 2 - metrics.tightBoundingRect.x
            y: (icon.height - metrics.tightBoundingRect.height) / 2 - metrics.tightBoundingRect.y - baselineOffset
        }
    }

    component MusicToolTip: Basic.ToolTip {
        id: tip
        objectName: "musicToolTip"
        popupType: Popup.Item
        delay: 500
        timeout: 5000
        padding: root.s(10)
        horizontalPadding: root.s(12)
        margins: root.s(8)
        implicitWidth: Math.min(root.s(280), implicitContentWidth + leftPadding + rightPadding)
        onAboutToShow: {
            let anchor = parent.mapToItem(root, 0, 0)
            x = Math.max(root.s(8) - anchor.x,
                Math.min((parent.width - width) / 2, root.width - root.s(8) - anchor.x - width))
            y = anchor.y - height - root.s(8) >= root.s(8) ? -height - root.s(8) : parent.height + root.s(8)
        }
        contentItem: Text {
            text: tip.text
            textFormat: Text.PlainText
            font.family: "JetBrains Mono"
            font.pixelSize: root.s(11)
            color: root.textColor
            wrapMode: Text.Wrap
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: root.s(10)
            color: Qt.tint(root.base, Qt.alpha(root.accent, 0.1))
            border.width: 1
            border.color: Qt.alpha(root.accent, 0.3)
        }
        enter: Transition {
            ParallelAnimation {
                NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 140 }
                NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: 140; easing.type: Easing.OutCubic }
            }
        }
        exit: Transition { NumberAnimation { property: "opacity"; from: 1; to: 0; duration: 100 } }
    }

    component MusicToolButton: Basic.ToolButton {
        id: control
        property string tooltipText: ""
        implicitWidth: root.s(34)
        implicitHeight: root.s(34)
        font.family: "Iosevka Nerd Font Propo"
        font.pixelSize: root.s(16)
        padding: 0
        leftInset: 0; rightInset: 0; topInset: 0; bottomInset: 0
        hoverEnabled: true
        contentItem: MusicIcon {
            text: control.text
            font: control.font
            color: control.enabled ? root.textColor : root.subtext
        }
        MusicToolTip {
            parent: control
            text: control.tooltipText
            visible: control.hovered && !control.down && control.enabled && text.length > 0 && !trackMenu.visible && !importMenu.visible
        }
        background: Rectangle {
            radius: root.s(10)
            color: control.down ? Qt.alpha(root.accent, 0.3) : control.hovered ? root.glass : "transparent"
            border.width: 1
            border.color: control.hovered || control.visualFocus ? root.glassBorder : "transparent"
            Behavior on color { ColorAnimation { duration: 180 } }
        }
    }

    component MusicMenu: Basic.Menu {
        id: menu
        parent: root
        popupType: Popup.Item
        width: root.s(270)
        padding: root.s(6)
        margins: root.s(8)
        function openAt(button) {
            let anchor = button.mapToItem(root, button.width, button.height)
            x = Math.max(root.s(8), Math.min(anchor.x - width, root.width - width - root.s(8)))
            y = Math.max(root.s(8), Math.min(anchor.y + root.s(6), root.height - implicitHeight - root.s(8)))
            open()
        }
        background: Rectangle {
            radius: root.s(14)
            color: Qt.tint(root.base, Qt.alpha(root.accent, 0.05))
            border.color: root.glassBorder
            border.width: 1
        }
        enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 140 } }
        exit: Transition { NumberAnimation { property: "opacity"; from: 1; to: 0; duration: 100 } }
    }

    component MusicTextField: Basic.TextField {
        id: control
        font.family: "JetBrains Mono"
        font.pixelSize: root.s(12)
        color: root.textColor
        placeholderTextColor: root.subtext
        selectionColor: root.blue
        selectedTextColor: root.base
        leftPadding: root.s(12)
        rightPadding: root.s(12)
        topPadding: root.s(10)
        bottomPadding: root.s(10)
        background: Rectangle {
            radius: root.s(10)
            color: root.glass
            border.width: 1
            border.color: control.activeFocus ? root.accent : root.glassBorder
            Behavior on border.color { ColorAnimation { duration: 180 } }
        }
    }

    component MusicComboBox: Basic.ComboBox {
        id: control
        font.family: "JetBrains Mono"
        font.pixelSize: root.s(11)
        leftPadding: root.s(10)
        rightPadding: root.s(26)
        topPadding: root.s(10)
        bottomPadding: root.s(10)
        contentItem: Text {
            leftPadding: root.s(3)
            text: control.displayText
            font: control.font
            color: root.textColor
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        indicator: Text {
            x: control.width - width - root.s(7)
            y: (control.height - height) / 2
            text: "⌄"
            color: root.mauve
            font.family: "JetBrains Mono"
            font.pixelSize: root.s(15)
        }
        delegate: Basic.ItemDelegate {
            width: control.width
            contentItem: Text {
                text: modelData
                font: control.font
                color: root.textColor
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
            }
            background: Rectangle {
                radius: root.s(5)
                color: highlighted ? root.surface2 : hovered ? root.surface1 : root.surface0
            }
        }
        background: Rectangle {
            radius: root.s(10)
            color: root.glass
            border.width: 1
            border.color: control.activeFocus ? root.accent : root.glassBorder
            Behavior on border.color { ColorAnimation { duration: 180 } }
        }
        popup.background: Rectangle {
            radius: root.s(12)
            color: root.base
            border.color: root.glassBorder
            border.width: 1
        }
    }

    component MusicSlider: Basic.Slider {
        id: control
        background: Rectangle {
            x: control.leftPadding + (control.vertical ? (control.availableWidth - width) / 2 : 0)
            y: control.topPadding + (control.vertical ? 0 : (control.availableHeight - height) / 2)
            width: control.vertical ? root.s(4) : control.availableWidth
            height: control.vertical ? control.availableHeight : root.s(4)
            radius: root.s(2)
            color: root.surface2
            Rectangle {
                y: control.vertical ? control.visualPosition * parent.height : 0
                width: control.vertical ? parent.width : control.visualPosition * parent.width
                height: control.vertical ? (1 - control.visualPosition) * parent.height : parent.height
                radius: parent.radius
                color: root.accent
            }
        }
        handle: Rectangle {
            x: control.leftPadding + (control.vertical ? (control.availableWidth - width) / 2 : control.visualPosition * (control.availableWidth - width))
            y: control.topPadding + (control.vertical ? control.visualPosition * (control.availableHeight - height) : (control.availableHeight - height) / 2)
            width: root.s(control.hovered || control.pressed ? 16 : 12)
            height: width
            radius: width / 2
            color: control.pressed ? Qt.lighter(root.accent, 1.2) : root.accent
            border.color: root.base
            border.width: 2
            Behavior on width { NumberAnimation { duration: 120 } }
        }
    }

    component MusicCheckBox: Basic.CheckBox {
        id: control
        font.family: "JetBrains Mono"
        font.pixelSize: root.s(11)
        contentItem: Text {
            text: control.text
            font: control.font
            color: control.enabled ? root.textColor : root.subtext
            verticalAlignment: Text.AlignVCenter
            leftPadding: control.indicator.width + control.spacing
        }
        indicator: Rectangle {
            implicitWidth: root.s(17)
            implicitHeight: root.s(17)
            x: control.leftPadding
            y: (control.height - height) / 2
            radius: root.s(5)
            color: control.checked ? root.mauve : root.base
            border.color: control.checked ? root.mauve : root.surface2
            Text {
                anchors.centerIn: parent
                text: "✓"
                color: root.base
                font.family: "JetBrains Mono"
                font.pixelSize: root.s(12)
                visible: control.checked
            }
        }
    }

    component MusicMenuItem: Basic.MenuItem {
        id: control
        property bool destructive: false
        implicitHeight: root.s(36)
        padding: root.s(10)
        leftInset: 0; rightInset: 0; topInset: 0; bottomInset: 0
        font.family: "JetBrains Mono"
        font.pixelSize: root.s(12)
        contentItem: Text {
            text: control.text
            font: control.font
            color: control.destructive ? theme.red : root.textColor
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        background: Rectangle {
            radius: root.s(9)
            color: control.highlighted || control.hovered ? Qt.alpha(root.accent, 0.14) : "transparent"
        }
    }

    Process {
        id: bridge
        command: ["python3", Qt.resolvedUrl("sync_player/service.py").toString().replace("file://", ""), "bridge"]
        running: true
        stdinEnabled: true
        stdout: SplitParser {
            onRead: data => {
                try { root.state = Object.assign({}, root.state, JSON.parse(data.trim())) }
                catch (error) { root.state = Object.assign({}, root.state, {error: "Некорректный ответ музыкального сервиса: " + error}) }
            }
        }
        onExited: (exitCode, exitStatus) => {
            root.state = Object.assign({}, root.state, {error: "Музыкальный сервис остановился (код " + exitCode + ")"})
            if (root.shouldRestartBridge) bridgeRestart.start()
        }
    }
    Timer { id: bridgeRestart; interval: 2000; onTriggered: bridge.running = true }
    Component.onDestruction: {
        root.shouldRestartBridge = false
        passwordField.clear()
    }

    Item {
        anchors.fill: parent
        scale: 0.95 + 0.05 * root.introMain
        opacity: root.introMain
        transform: Translate { y: root.s(20) * (1 - root.introMain) }
        Rectangle {
            anchors.fill: parent
            radius: root.s(20)
            color: root.base
            border.color: root.surface0
            border.width: 1
            clip: true
            Rectangle {
                width: parent.width * 0.8; height: width; radius: width / 2
                x: (parent.width - width) / 2 + Math.cos(root.orbitAngle * 2) * root.s(150)
                y: (parent.height - height) / 2 + Math.sin(root.orbitAngle * 2) * root.s(100)
                color: root.accent; opacity: 0.06
            }
            Rectangle {
                width: parent.width * 0.9; height: width; radius: width / 2
                x: (parent.width - width) / 2 + Math.sin(root.orbitAngle * 1.5) * root.s(-150)
                y: (parent.height - height) / 2 + Math.cos(root.orbitAngle * 1.5) * root.s(-100)
                color: Qt.lighter(root.accent, 1.3); opacity: 0.04
            }
        }
        ColumnLayout {
            anchors.fill: parent; anchors.margins: root.s(24); spacing: root.s(14)
            RowLayout {
                Layout.fillWidth: true; spacing: root.s(9)
                Text { text: "\uf001"; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(16); color: root.accent }
                MusicLabel { text: "Музыка"; font.pixelSize: root.s(14); font.bold: true; Layout.fillWidth: true }
                Rectangle { width: root.s(6); height: width; radius: width / 2; color: root.state.account && root.state.account.authenticated ? theme.green : root.subtext }
                MusicLabel { text: root.state.account && root.state.account.authenticated ? root.state.account.username : "Офлайн"; font.pixelSize: root.s(11); color: root.subtext; Layout.maximumWidth: root.s(180); elide: Text.ElideRight }
                MusicToolButton { text: "\uf013"; tooltipText: "Настройки"; onClicked: root.page = root.page === "settings" ? "library" : "settings" }
            }
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: root.s(164)
                opacity: root.introContent
                transform: Translate { y: root.s(12) * (1 - root.introContent) }
                RowLayout {
                    anchors.fill: parent; spacing: root.s(24)
                    Item {
                        Layout.preferredWidth: root.s(144); Layout.preferredHeight: root.s(144)
                        Rectangle { anchors.centerIn: parent; width: root.s(144); height: width; radius: width / 2; color: Qt.alpha(root.accent, 0.06); border.width: 1; border.color: Qt.alpha(root.accent, 0.2) }
                        Rectangle {
                            anchors.centerIn: parent; width: root.s(126); height: width; radius: width / 2
                            gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: root.accent } GradientStop { position: 1; color: Qt.lighter(root.accent, 1.25) } }
                            opacity: 0.15
                        }
                        Rectangle {
                            anchors.centerIn: parent; width: root.s(112); height: width; radius: width / 2; color: theme.crust
                            border.color: Qt.alpha(root.accent, 0.5); border.width: 1
                            Repeater {
                                model: 4
                                Rectangle { required property int index; anchors.centerIn: parent; width: root.s(98 - index * 14); height: width; radius: width / 2; color: "transparent"; border.width: 1; border.color: Qt.alpha(root.accent, 0.12) }
                            }
                            MusicArtwork {
                                id: heroArtwork
                                anchors.fill: parent
                                source: root.imageUrl(root.state.current ? root.state.current.art : "")
                                cornerRadius: width / 2
                            }
                            Rectangle {
                                anchors.centerIn: parent; width: root.s(46); height: width; radius: width / 2
                                visible: !heroArtwork.ready
                                color: root.accent
                                Text { anchors.centerIn: parent; text: "\uf001"; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(22); color: theme.crust }
                            }
                        }
                        Rectangle {
                            width: root.s(28); height: width; radius: width / 2
                            x: parent.width - width; y: parent.height - height - root.s(6)
                            color: root.accent; border.width: root.s(3); border.color: root.base
                            Text { anchors.centerIn: parent; text: root.waitingForAudio ? "\uf019" : root.state.status === "Playing" ? "\uf028" : "\uf001"; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(11); color: theme.crust }
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: root.s(5)
                        MusicLabel {
                            text: root.waitingForAudio ? "ЗАГРУЗКА" : root.state.status === "Playing" ? "СЕЙЧАС ИГРАЕТ" : root.state.status === "Paused" ? "НА ПАУЗЕ" : "ВАША МУЗЫКА"
                            color: root.accent; font.pixelSize: root.s(9); font.letterSpacing: root.s(2)
                        }
                        MusicLabel {
                            text: root.state.current ? (root.state.current.name || "Выберите трек") : "Выберите трек"
                            font.pixelSize: root.s(20); font.weight: Font.Black
                            elide: Text.ElideRight; Layout.fillWidth: true
                        }
                        MusicLabel {
                            text: root.waitingForAudio ? root.downloadMessage : root.state.current ? (root.state.current.artist || "Ваша библиотека всегда рядом") : "Ваша библиотека всегда рядом"
                            color: root.waitingForAudio ? root.accent : root.subtext; font.pixelSize: root.s(12); elide: Text.ElideRight; Layout.fillWidth: true
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: root.s(8)
                            MusicLabel { visible: !root.waitingForAudio; text: root.formatTime(root.state.position || 0); color: root.subtext; font.pixelSize: root.s(9) }
                            MusicSlider {
                                id: progress; visible: !root.waitingForAudio; Layout.fillWidth: true; Layout.preferredHeight: root.s(22)
                                from: 0; to: Math.max(1, Number(root.state.duration) || 0)
                                value: root.seeking ? value : Number(root.state.position) || 0
                                onPressedChanged: { root.seeking = pressed; if (!pressed) root.send("seek", {position:Math.round(value)}) }
                            }
                            Basic.ProgressBar {
                                id: downloadProgress; visible: root.waitingForAudio; Layout.fillWidth: true; Layout.preferredHeight: root.s(22)
                                from: 0; to: 1; value: root.currentDownload ? Number(root.currentDownload.progress || 0) : 0
                                background: Rectangle { y: (downloadProgress.height - height) / 2; height: root.s(4); radius: height / 2; color: root.surface2 }
                                contentItem: Item { Rectangle { anchors.verticalCenter: parent.verticalCenter; height: root.s(4); radius: height / 2; width: parent.width * downloadProgress.visualPosition; color: root.accent } }
                            }
                            MusicLabel { visible: !root.waitingForAudio; text: root.formatTime(root.state.duration || 0); color: root.subtext; font.pixelSize: root.s(9) }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: root.s(6)
                            MusicToolButton { text: "\uf048"; tooltipText: "Предыдущий трек"; onClicked: root.send("previous") }
                            Basic.Button {
                                id: playButton
                                implicitWidth: root.s(42); implicitHeight: root.s(42)
                                enabled: !(root.waitingForAudio && root.currentDownload.total)
                                hoverEnabled: true
                                padding: 0
                                leftInset: 0; rightInset: 0; topInset: 0; bottomInset: 0
                                MusicToolTip {
                                    parent: playButton
                                    text: root.state.status === "Playing" ? "Пауза" : "Воспроизвести"
                                    visible: playButton.hovered && !playButton.down && playButton.enabled && !trackMenu.visible && !importMenu.visible
                                }
                                scale: down ? 0.93 : hovered ? 1.05 : 1
                                Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutBack } }
                                contentItem: MusicIcon { text: root.waitingForAudio ? "\uf019" : root.state.status === "Playing" ? "\uf04c" : "\uf04b"; color: theme.crust }
                                background: Rectangle { radius: width / 2; opacity: playButton.enabled ? 1 : 0.5; gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: root.accent } GradientStop { position: 1; color: Qt.lighter(root.accent, 1.25) } } }
                                onClicked: root.send("toggle")
                            }
                            MusicToolButton { text: "\uf051"; tooltipText: "Следующий трек"; onClicked: root.send("next") }
                            MusicToolButton {
                                text: root.state.mode === "shuffle" ? "\uf074" : root.state.mode === "repeat_one" ? "\uf01e" : "\uf03a"
                                tooltipText: root.state.mode === "shuffle" ? "Случайный порядок" : root.state.mode === "repeat_one" ? "Повтор одного" : "По порядку"
                                onClicked: root.send("mode", {value:root.state.mode === "sequential" ? "shuffle" : root.state.mode === "shuffle" ? "repeat_one" : "sequential"})
                            }
                            Item { Layout.fillWidth: true }
                            MusicToolButton { text: root.state.volume > 0 ? "\uf028" : "\uf026"; tooltipText: "Выключить / включить звук"; onClicked: root.send("mute") }
                            MusicSlider { Layout.preferredWidth: root.s(70); from: 0; to: 1; value: root.state.volume || 0; onMoved: root.send("volume", {value:value}) }
                        }
                    }
                }
            }
            Rectangle {
                id: tabs
                Layout.fillWidth: true; Layout.preferredHeight: root.s(46)
                radius: root.s(14); color: root.glass; border.width: 1; border.color: root.glassBorder
                readonly property int activeIndex: ["library", "playlists", "queue", "history"].indexOf(root.page)
                Rectangle {
                    width: (parent.width - root.s(8)) / 4; height: parent.height - root.s(8); y: root.s(4)
                    x: root.s(4) + Math.max(0, tabs.activeIndex) * width
                    visible: tabs.activeIndex >= 0; radius: root.s(10)
                    gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: root.accent } GradientStop { position: 1; color: Qt.lighter(root.accent, 1.15) } }
                    Behavior on x { NumberAnimation { duration: 450; easing.type: Easing.OutBack; easing.overshoot: 1.1 } }
                }
                Row {
                    anchors.fill: parent; anchors.margins: root.s(4)
                    Repeater {
                        model: [{id:"library", label:"Треки", icon:"\uf001"}, {id:"playlists", label:"Плейлисты", icon:"\uf03a"}, {id:"queue", label:"Очередь", icon:"\uf0cb"}, {id:"history", label:"История", icon:"\uf1da"}]
                        delegate: Item {
                            required property var modelData
                            width: (tabs.width - root.s(8)) / 4; height: parent.height
                            Row {
                                anchors.centerIn: parent; spacing: root.s(8)
                                Text { text: modelData.icon; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(14); color: root.page === modelData.id ? theme.crust : tabMouse.containsMouse ? root.textColor : root.subtext }
                                MusicLabel { text: modelData.label; font.pixelSize: root.s(11); font.bold: true; color: root.page === modelData.id ? theme.crust : tabMouse.containsMouse ? root.textColor : root.subtext }
                            }
                            MouseArea { id: tabMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.page = modelData.id }
                        }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: root.s(120)
                radius: root.s(14); color: "transparent"; clip: true
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 0; spacing: root.s(10)
                    RowLayout {
                        Layout.fillWidth: true; Layout.fillHeight: false; visible: root.page === "library"
                        MusicTextField { Layout.fillWidth: true; Layout.fillHeight: true; placeholderText: "Поиск в библиотеке…"; text: root.searchText; onTextChanged: root.searchText = text }
                        MusicComboBox {
                            Layout.preferredWidth: root.s(135)
                            Layout.fillHeight: true
                            model: ["Недавние", "Название", "Исполнитель"]
                            currentIndex: root.sortMode === "title" ? 1 : root.sortMode === "artist" ? 2 : 0
                            onActivated: index => root.sortMode = ["recent", "title", "artist"][index]
                        }
                        MusicButton { Layout.fillHeight: true; text: "+ Импорт"; onClicked: importMenu.openAt(this) }
                    }
                    RowLayout {
                        Layout.fillWidth: true; visible: root.page === "playlists"
                        MusicLabel { text: "Плейлисты"; color: root.textColor; font.bold: true; Layout.fillWidth: true }
                        MusicButton { text: "+ Создать"; onClicked: createPlaylistDialog.open() }
                    }
                    RowLayout {
                        Layout.fillWidth: true; visible: root.page === "playlists"
                        MusicComboBox {
                            id: playlistSelector; Layout.fillWidth: true
                            model: root.playlists().map(p => p.name)
                            currentIndex: Math.max(0, root.playlists().findIndex(p => p.id === root.selectedPlaylist))
                            onActivated: index => root.selectedPlaylist = root.playlists()[index] ? root.playlists()[index].id : ""
                            Component.onCompleted: if (!root.selectedPlaylist && root.playlists().length) root.selectedPlaylist = root.playlists()[0].id
                        }
                        MusicButton { text: "Переименовать"; enabled: !!root.selectedPlaylist; onClicked: renamePlaylistDialog.open() }
                        MusicButton { text: "Удалить"; enabled: !!root.selectedPlaylist; onClicked: deletePlaylistDialog.open() }
                    }
                    RowLayout {
                        Layout.fillWidth: true; visible: root.page === "queue"
                        MusicLabel { text: "Очередь воспроизведения"; color: root.textColor; font.bold: true; Layout.fillWidth: true }
                        MusicButton { text: "Очистить"; enabled: root.queue().length > 0; onClicked: root.send("queue_clear") }
                    }
                    RowLayout {
                        Layout.fillWidth: true; visible: root.page === "history"
                        MusicLabel { text: "Недавно прослушано"; color: root.textColor; font.bold: true; Layout.fillWidth: true }
                        MusicButton { text: "Очистить"; onClicked: clearHistoryDialog.open() }
                    }
                    ListView {
                        id: list; Layout.fillWidth: true; Layout.fillHeight: true; clip: true; spacing: root.s(8)
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: Basic.ScrollBar { policy: ScrollBar.AsNeeded }
                        visible: root.page !== "settings"
                        model: root.page === "library" ? root.filteredTracks()
                             : root.page === "playlists" ? root.selectedTracks()
                             : root.page === "queue" ? root.queue()
                             : root.page === "history" ? (root.state.history || []) : []
                        delegate: Rectangle {
                            required property var modelData
                            required property int index
                            id: trackRow
                            readonly property bool isCurrent: !!root.state.current && root.state.current.id === (modelData.track_id || modelData.id)
                            width: list.width; height: root.s(60); radius: root.s(14)
                            color: isCurrent ? Qt.alpha(root.accent, 0.16) : rowMouse.containsMouse ? "#0fffffff" : "#05ffffff"
                            border.width: 1
                            border.color: isCurrent ? Qt.alpha(root.accent, 0.55) : root.glassBorder
                            Behavior on color { ColorAnimation { duration: 200 } }
                            MouseArea {
                                id: rowMouse
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.playRow(trackRow.modelData, trackRow.index)
                            }
                            RowLayout {
                                anchors.fill: parent; anchors.leftMargin: root.s(10); anchors.rightMargin: root.s(8); spacing: root.s(10)
                                Rectangle {
                                    Layout.preferredWidth: root.s(40); Layout.preferredHeight: root.s(40); radius: root.s(10); color: Qt.alpha(root.accent, 0.12)
                                    MusicArtwork {
                                        id: rowArtwork
                                        anchors.fill: parent
                                        source: root.imageUrl(modelData.art)
                                    }
                                    Text { anchors.centerIn: parent; text: trackRow.isCurrent && root.state.status === "Playing" ? "\uf028" : "\uf001"; font.family: "Iosevka Nerd Font"; font.pixelSize: root.s(16); color: root.accent; visible: !rowArtwork.ready }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: root.s(3)
                                    MusicLabel { text: modelData.name || "Без названия"; color: trackRow.isCurrent ? root.accent : root.textColor; font.bold: trackRow.isCurrent; elide: Text.ElideRight; Layout.fillWidth: true }
                                    MusicLabel { text: (modelData.artist || "Неизвестный исполнитель") + (modelData.album ? " · " + modelData.album : "") + (root.page === "history" && modelData.played_at ? " · " + Qt.formatDateTime(new Date(Number(modelData.played_at) * 1000), "dd.MM · HH:mm") : ""); color: root.subtext; font.pixelSize: root.s(11); elide: Text.ElideRight; Layout.fillWidth: true }
                                }
                                MusicLabel {
                                    visible: root.page !== "history" && !modelData.available
                                    readonly property var download: root.downloadFor(modelData.id)
                                    text: download && download.total ? "↓ " + Math.floor(Number(download.progress || 0) * 100) + "%" : "Облако"
                                    color: root.mauve; font.pixelSize: root.s(10)
                                }
                                MusicLabel { text: root.formatTime(modelData.duration_seconds || modelData.listened_seconds || 0); color: root.subtext; font.pixelSize: root.s(11) }
                                MusicToolButton {
                                    text: "\uf04b"
                                    tooltipText: "Воспроизвести"
                                    onClicked: root.playRow(modelData, index)
                                }
                                MusicToolButton { visible: root.page === "queue"; text: "\uf00d"; tooltipText: "Убрать из очереди"; onClicked: root.send("queue_remove", {index:index}) }
                                MusicToolButton { objectName: "trackActionsButton"; visible: root.page === "library"; text: "\uf141"; tooltipText: "Действия с треком"; onClicked: trackMenu.openFor(this, modelData) }
                                MusicToolButton { visible: root.page === "playlists" && !!root.selectedPlaylist; text: "\uf068"; tooltipText: "Убрать из плейлиста"; onClicked: root.send("playlist_remove", {id:root.selectedPlaylist, track_id:modelData.id}) }
                                MusicToolButton { visible: root.page === "playlists" && !!root.selectedPlaylist; text: "\uf07d"; tooltipText: "Переместить трек"; onClicked: moveTrackDialog.index = index, moveTrackDialog.open() }
                                MusicToolButton { visible: root.page === "queue"; text: "\uf07d"; tooltipText: "Переместить трек"; onClicked: queueMoveDialog.index = index, queueMoveDialog.open() }
                            }
                        }
                        MusicLabel {
                            anchors.centerIn: parent; visible: root.page !== "settings" && list.count === 0
                            text: root.page === "library" ? "Библиотека пуста — импортируйте аудиофайлы"
                                : root.page === "playlists" ? "Выберите плейлист или создайте новый"
                                : root.page === "queue" ? "Очередь пуста" : "История пока пуста"
                            color: root.subtext; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter
                        }
                    }
                    ScrollView {
                        id: settingsScroll
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        visible: root.page === "settings"
                        clip: true
                        contentWidth: availableWidth
                        ColumnLayout {
                            width: settingsScroll.availableWidth
                            spacing: root.s(8)
                            MusicLabel { text: "Подключение и синхронизация"; color: root.textColor; font.bold: true }
                            GridLayout {
                                Layout.fillWidth: true
                                columns: 2
                                columnSpacing: root.s(6)
                                rowSpacing: root.s(4)
                                    MusicTextField {
                                    id: serverField
                                    Layout.fillWidth: true
                                    placeholderText: "music.gletchick.com:443"
                                    text: root.state.config ? root.state.config.server : ""
                                }
                                    MusicTextField {
                                    id: deviceField
                                    Layout.fillWidth: true
                                    placeholderText: "Имя устройства"
                                    text: root.state.config ? (root.state.config.device_name || root.state.account.device_name || "") : ""
                                }
                                MusicCheckBox { id: tlsCheck; text: "TLS"; checked: !root.state.config || root.state.config.tls }
                                MusicCheckBox { id: autoDownload; text: "Автозагрузка файлов"; checked: !root.state.config || root.state.config.auto_download }
                                MusicButton {
                                    text: "Сохранить настройки"
                                    onClicked: root.send("settings", {server:serverField.text,tls:tlsCheck.checked,auto_download:autoDownload.checked,device_name:deviceField.text})
                                }
                                MusicButton {
                                    text: root.state.sync && root.state.sync.busy ? "Синхронизация…" : "Синхронизировать"
                                    enabled: !(root.state.sync && root.state.sync.busy)
                                    onClicked: root.send("sync")
                                }
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: root.surface1 }
                            MusicLabel {
                                text: root.state.account && root.state.account.authenticated
                                      ? "Аккаунт: " + (root.state.account.username || "") : "Вход или регистрация"
                                color: root.textColor
                                font.bold: true
                            }
                            GridLayout {
                                Layout.fillWidth: true
                                columns: 2
                                columnSpacing: root.s(6)
                                rowSpacing: root.s(4)
                                visible: !(root.state.account && root.state.account.authenticated)
                                MusicTextField { id: userField; Layout.fillWidth: true; placeholderText: "Имя пользователя" }
                                MusicTextField { id: passwordField; Layout.fillWidth: true; placeholderText: "Пароль"; echoMode: TextInput.Password }
                                MusicTextField { id: authDeviceField; Layout.fillWidth: true; placeholderText: "Имя устройства" }
                                MusicCheckBox { text: "Регистрация"; checked: root.registerMode; onToggled: root.registerMode = checked }
                                MusicButton {
                                    text: root.registerMode ? "Создать аккаунт" : "Войти"
                                    onClicked: {
                                        root.send(root.registerMode ? "register" : "login", {username:userField.text,password:passwordField.text,device_name:authDeviceField.text})
                                        passwordField.clear()
                                    }
                                }
                                MusicButton { text: "Эквалайзер"; onClicked: eqDialog.open() }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                visible: root.state.account && root.state.account.authenticated
                                MusicLabel { text: "Управление аккаунтом"; color: root.subtext; Layout.fillWidth: true }
                                MusicButton { text: "Выйти"; onClicked: logoutDialog.open() }
                                MusicButton { text: "Эквалайзер"; onClicked: eqDialog.open() }
                            }
                            MusicLabel {
                                text: root.state.sync && root.state.sync.status ? root.state.sync.status : "Синхронизация"
                                color: root.subtext
                                wrapMode: Text.Wrap
                            }
                            ListView {
                                Layout.fillWidth: true
                                Layout.preferredHeight: Math.min(root.s(112), contentHeight)
                                clip: true
                                model: root.state.sync && root.state.sync.conflicts ? root.state.sync.conflicts : []
                                delegate: RowLayout {
                                    required property var modelData
                                    width: ListView.view.width
                                    MusicLabel { text: "Конфликт: " + (modelData.name || modelData.id || "запись"); color: theme.yellow; Layout.fillWidth: true; elide: Text.ElideRight }
                                    MusicButton { text: "Моя версия"; onClicked: root.send("resolve_conflict", {kind:modelData.kind || "tracks",id:modelData.id,choice:"local"}) }
                                    MusicButton { text: "С сервера"; onClicked: root.send("resolve_conflict", {kind:modelData.kind || "tracks",id:modelData.id,choice:"server"}) }
                                }
                            }
                            ListView {
                                Layout.fillWidth: true
                                Layout.preferredHeight: Math.min(root.s(54), contentHeight)
                                clip: true
                                orientation: ListView.Horizontal
                                model: root.state.sync && root.state.sync.downloads ? root.state.sync.downloads : []
                                delegate: MusicLabel {
                                    required property var modelData
                                    text: (modelData.name || modelData.id || "Трек") + ": " + (modelData.status || "")
                                    color: modelData.status === "failed" ? theme.red : root.subtext
                                    padding: root.s(5)
                                }
                            }
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                MusicLabel {
                    Layout.fillWidth: true
                    text: root.statusMessage || (root.tracks().length + " треков · " + root.tracks().filter(t => t.available).length + " на устройстве")
                    color: root.state.error || (root.state.sync && root.state.sync.error) ? theme.red : root.subtext
                    elide: Text.ElideRight; font.pixelSize: root.s(10)
                }
                MusicButton { text: root.state.sync && root.state.sync.busy ? "Синхронизация…" : "Синхронизировать"; enabled: !(root.state.sync && root.state.sync.busy); onClicked: root.send("sync") }
            }
        }
    }

    MusicMenu {
        id: trackMenu
        objectName: "trackActionsMenu"
        property var track: ({})
        function openFor(button, item) {
            track = Object.assign({}, item)
            openAt(button)
        }
        MusicMenuItem { text: "Добавить в очередь"; onTriggered: root.send("enqueue", {id:trackMenu.track.id}) }
        MusicMenuItem { text: "Скачать"; onTriggered: root.send("download", {id:trackMenu.track.id}) }
        MusicMenuItem { text: "Добавить в плейлист…"; onTriggered: addToPlaylistDialog.trackId = trackMenu.track.id, addToPlaylistDialog.open() }
        MusicMenuItem { text: "Изменить метаданные"; onTriggered: { editTrackDialog.track = trackMenu.track; editTrackDialog.open() } }
        MusicMenuItem { text: "Удалить трек…"; destructive: true; onTriggered: { deleteTrackDialog.track = trackMenu.track; deleteTrackDialog.open() } }
    }
    MusicMenu {
        id: importMenu
        objectName: "musicImportMenu"
        MusicMenuItem { text: "Выбрать аудиофайлы…"; onTriggered: fileDialog.open() }
        MusicMenuItem { text: "Импортировать папку…"; onTriggered: folderDialog.open() }
        MusicMenuItem { text: "Импорт из Downloads"; onTriggered: root.send("import", {paths:[Quickshell.env("HOME") + "/Downloads"]}) }
        MusicMenuItem { text: "Импортировать по URL…"; onTriggered: urlDialog.open() }
    }
    FileDialog {
        id: fileDialog; title: "Выберите аудиофайлы"; fileMode: FileDialog.OpenFiles
        onAccepted: root.send("import", {paths:selectedFiles.map(f => decodeURIComponent(f.toString().replace(/^file:\/\//, "")))})
    }
    FolderDialog {
        id: folderDialog; title: "Выберите папку с музыкой"
        onAccepted: root.send("import", {paths:[decodeURIComponent(selectedFolder.toString().replace(/^file:\/\//, ""))]})
    }
    MusicDialog {
        id: createPlaylistDialog; title: "Новый плейлист"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: MusicTextField { id: newPlaylistName; placeholderText: "Название" }
        onAccepted: if (newPlaylistName.text.trim()) root.send("playlist_create", {name:newPlaylistName.text.trim()})
    }
    MusicDialog {
        id: renamePlaylistDialog; title: "Переименовать плейлист"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: MusicTextField { id: renamedPlaylist; text: { let p = root.playlists().find(x => x.id === root.selectedPlaylist); return p ? p.name : "" } }
        onAccepted: if (renamedPlaylist.text.trim()) root.send("playlist_rename", {id:root.selectedPlaylist,name:renamedPlaylist.text.trim()})
    }
    MusicDialog {
        id: deletePlaylistDialog; title: "Удалить плейлист?"; modal: true; standardButtons: Dialog.Yes | Dialog.No
        MusicLabel { text: "Плейлист будет удалён." }
        onAccepted: root.send("playlist_delete", {id:root.selectedPlaylist})
    }
    MusicDialog {
        id: deleteTrackDialog; objectName: "deleteTrackDialog"; property var track: ({}); title: "Удалить трек?"; modal: true; standardButtons: Dialog.Yes | Dialog.No
        MusicLabel { text: "Удалить «" + (deleteTrackDialog.track.name || "трек") + "» из библиотеки?" }
        onAccepted: root.send("track_delete", {id:deleteTrackDialog.track.id})
    }
    MusicDialog {
        id: logoutDialog; title: "Выйти из аккаунта?"; modal: true; standardButtons: Dialog.Yes | Dialog.No
        MusicLabel { text: "Локальная библиотека будет очищена согласно поведению сервиса." }
        onAccepted: root.send("logout")
    }
    MusicDialog {
        id: clearHistoryDialog; title: "Очистить историю?"; modal: true; standardButtons: Dialog.Yes | Dialog.No
        MusicLabel { text: "История прослушивания будет удалена." }
        onAccepted: root.send("history_clear")
    }
    MusicDialog {
        id: urlDialog; objectName: "urlDialog"; title: "Импорт по URL"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: ColumnLayout {
            MusicTextField { id: urlInput; Layout.preferredWidth: root.s(340); placeholderText: "URL аудио" }
            MusicTextField { id: urlName; placeholderText: "Название" }
            MusicTextField { id: urlArtist; placeholderText: "Исполнитель" }
            MusicTextField { id: urlAlbum; placeholderText: "Альбом (необязательно)" }
        }
        onAccepted: root.send("import_url", {url:urlInput.text,name:urlName.text,artist:urlArtist.text,album:urlAlbum.text})
    }
    MusicDialog {
        id: editTrackDialog; property var track: ({}); title: "Метаданные трека"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: ColumnLayout {
            MusicTextField { id: editName; placeholderText: "Название"; text: editTrackDialog.track.name || "" }
            MusicTextField { id: editArtist; placeholderText: "Исполнитель"; text: editTrackDialog.track.artist || "" }
            MusicTextField { id: editAlbum; placeholderText: "Альбом"; text: editTrackDialog.track.album || "" }
        }
        onAccepted: root.send("track_update", {id:editTrackDialog.track.id,name:editName.text,artist:editArtist.text,album:editAlbum.text})
    }
    MusicDialog {
        id: addToPlaylistDialog; property string trackId: ""; title: "Добавить в плейлист"; modal: true; standardButtons: Dialog.Cancel
        contentItem: ColumnLayout {
            Repeater {
                model: root.playlists()
                delegate: MusicButton {
                    required property var modelData
                    text: modelData.name
                    onClicked: { root.send("playlist_add", {id:modelData.id,track_id:addToPlaylistDialog.trackId}); addToPlaylistDialog.close() }
                }
            }
        }
    }
    MusicDialog {
        id: moveTrackDialog; property int index: 0; title: "Переместить трек"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: SpinBox { id: playlistMoveTarget; from: 0; to: Math.max(0,root.selectedTracks().length-1); value: moveTrackDialog.index }
        onAccepted: root.send("playlist_move", {id:root.selectedPlaylist,index:moveTrackDialog.index,to:playlistMoveTarget.value})
    }
    MusicDialog {
        id: queueMoveDialog; property int index: 0; title: "Переместить в очередь"; modal: true; standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: SpinBox { id: queueMoveTarget; from: 0; to: Math.max(0,root.queue().length-1); value: queueMoveDialog.index }
        onAccepted: root.send("queue_move", {index:queueMoveDialog.index,to:queueMoveTarget.value})
    }
    MusicDialog {
        id: eqDialog; objectName: "eqDialog"; title: "Эквалайзер"
        width: root.s(560); height: root.s(350); standardButtons: Dialog.Close
        contentItem: ColumnLayout {
            spacing: root.s(12)
            Row {
                Layout.fillWidth: true; Layout.fillHeight: true
                Repeater {
                    model: ["32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"]
                    delegate: ColumnLayout {
                        required property int index
                        required property string modelData
                        width: parent.width / 10; height: parent.height
                        spacing: root.s(8)
                        MusicLabel { text: bandSlider.value.toFixed(0); color: root.accent; font.pixelSize: root.s(10); Layout.alignment: Qt.AlignHCenter }
                        MusicSlider {
                            id: bandSlider
                            Layout.fillHeight: true; Layout.alignment: Qt.AlignHCenter
                            implicitWidth: root.s(28)
                            orientation: Qt.Vertical; from: -12; to: 12
                            value: root.state.equalizer && root.state.equalizer[index] !== undefined ? root.state.equalizer[index] : 0
                            onMoved: {
                                let bands = root.state.equalizer ? root.state.equalizer.slice() : [0,0,0,0,0,0,0,0,0,0]
                                bands[index] = value
                                root.send("equalizer", {bands:bands})
                            }
                        }
                        MusicLabel { text: modelData; color: root.subtext; font.pixelSize: root.s(10); Layout.alignment: Qt.AlignHCenter }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                MusicLabel { text: "Частота, Гц · усиление от −12 до +12 дБ"; color: root.subtext; font.pixelSize: root.s(10); Layout.fillWidth: true }
                MusicButton { text: "Сбросить"; onClicked: root.send("equalizer", {bands:[0,0,0,0,0,0,0,0,0,0]}) }
            }
        }
    }
}
