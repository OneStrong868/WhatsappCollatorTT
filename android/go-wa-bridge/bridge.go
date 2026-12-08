package wabridge

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	_ "github.com/mattn/go-sqlite3"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

// EventListener receives real-time WhatsApp events in Kotlin.
type EventListener interface {
	OnQRCode(code string)
	OnPairingCode(code string)
	OnConnected(myJid string)
	OnDisconnected(reason string)
	OnMessage(msgJson string)
	OnError(message string)
}

type chatTarget struct {
	JID  string `json:"jid"`
	Name string `json:"name"`
}

type incomingMessagePayload struct {
	MsgID       string `json:"msg_id"`
	ChatJID     string `json:"chat_jid"`
	ChatName    string `json:"chat_name"`
	SenderJID   string `json:"sender_jid"`
	SenderName  string `json:"sender_name"`
	IsGroup     bool   `json:"is_group"`
	IsFromMe    bool   `json:"is_from_me"`
	Text        string `json:"text"`
	MediaKind   string `json:"media_kind,omitempty"`
	MediaPath   string `json:"media_path,omitempty"`
	MediaMime   string `json:"media_mime,omitempty"`
	Caption     string `json:"caption,omitempty"`
	FileName    string `json:"filename,omitempty"`
	PTT         bool   `json:"ptt,omitempty"`
	TimestampMs int64  `json:"timestamp_ms"`
}

type exportLinksResult struct {
	URLs    []string `json:"urls"`
	Skipped int      `json:"skipped"`
}

// Bridge wraps a single whatsmeow.Client for gomobile/Android.
type Bridge struct {
	mu         sync.Mutex
	client     *whatsmeow.Client
	container  *sqlstore.Container
	listener   EventListener
	mediaDir   string
	groupNames map[string]string
}

// NewBridge creates an unstarted Bridge instance.
func NewBridge(mediaDir string) *Bridge {
	return &Bridge{
		mediaDir:   mediaDir,
		groupNames: make(map[string]string),
	}
}

// Start opens the SQLite session store and connects to WhatsApp.
func (b *Bridge) Start(dbPath string, listener EventListener) error {
	b.mu.Lock()
	defer b.mu.Unlock()

	if b.client != nil && b.client.IsConnected() {
		return nil
	}
	b.listener = listener

	if b.mediaDir != "" {
		_ = os.MkdirAll(b.mediaDir, 0o755)
	}

	dsn := fmt.Sprintf("file:%s?_foreign_keys=on", dbPath)
	container, err := sqlstore.New(context.Background(), "sqlite3", dsn, waLog.Noop)
	if err != nil {
		return err
	}
	deviceStore, err := container.GetFirstDevice(context.Background())
	if err != nil {
		return err
	}

	client := whatsmeow.NewClient(deviceStore, waLog.Noop)
	b.container = container
	b.client = client

	client.AddEventHandler(func(rawEvt interface{}) {
		b.handleEvent(rawEvt)
	})

	if client.Store.ID == nil {
		qrChan, err := client.GetQRChannel(context.Background())
		if err != nil {
			return err
		}
		if err := client.Connect(); err != nil {
			return err
		}
		go func() {
			for evt := range qrChan {
				if evt.Event == "code" && b.listener != nil {
					b.listener.OnQRCode(evt.Code)
				}
			}
		}()
	} else {
		if err := client.Connect(); err != nil {
			return err
		}
	}
	return nil
}

// RequestPairingCode links this device using an 8-digit phone-number pairing code.
func (b *Bridge) RequestPairingCode(phoneNumber string) (string, error) {
	b.mu.Lock()
	client := b.client
	b.mu.Unlock()
	if client == nil {
		return "", errors.New("bridge not started")
	}
	code, err := client.PairPhone(context.Background(), phoneNumber, true, whatsmeow.PairClientChrome, "Chrome (Android)")
	if err != nil {
		return "", err
	}
	if b.listener != nil {
		b.listener.OnPairingCode(code)
	}
	return code, nil
}

// Stop disconnects the WhatsApp client.
func (b *Bridge) Stop() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.client != nil {
		b.client.Disconnect()
		b.client = nil
	}
	if b.container != nil {
		_ = b.container.Close()
		b.container = nil
	}
}

// IsConnected reports whether WhatsApp is currently connected and logged in.
func (b *Bridge) IsConnected() bool {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	return c != nil && c.IsConnected() && c.Store.ID != nil
}

func (b *Bridge) handleEvent(rawEvt interface{}) {
	switch evt := rawEvt.(type) {
	case *events.Connected:
		if b.listener != nil && b.client != nil && b.client.Store.ID != nil {
			b.listener.OnConnected(b.client.Store.ID.ToNonAD().String())
		}
	case *events.Disconnected:
		if b.listener != nil {
			b.listener.OnDisconnected("disconnected")
		}
	case *events.LoggedOut:
		if b.listener != nil {
			b.listener.OnDisconnected("logged_out")
		}
	case *events.Message:
		b.handleMessage(evt)
	}
}

func unwrapMsg(msg *waE2E.Message, depth int) *waE2E.Message {
	if msg == nil || depth > 5 {
		return msg
	}
	if msg.GetEphemeralMessage() != nil {
		return unwrapMsg(msg.GetEphemeralMessage().GetMessage(), depth+1)
	}
	if msg.GetViewOnceMessage() != nil {
		return unwrapMsg(msg.GetViewOnceMessage().GetMessage(), depth+1)
	}
	if msg.GetViewOnceMessageV2() != nil {
		return unwrapMsg(msg.GetViewOnceMessageV2().GetMessage(), depth+1)
	}
	if msg.GetViewOnceMessageV2Extension() != nil {
		return unwrapMsg(msg.GetViewOnceMessageV2Extension().GetMessage(), depth+1)
	}
	if msg.GetDocumentWithCaptionMessage() != nil {
		return unwrapMsg(msg.GetDocumentWithCaptionMessage().GetMessage(), depth+1)
	}
	if msg.GetEditedMessage() != nil {
		inner := msg.GetEditedMessage().GetMessage()
		if inner.GetProtocolMessage() != nil && inner.GetProtocolMessage().GetEditedMessage() != nil {
			return unwrapMsg(inner.GetProtocolMessage().GetEditedMessage(), depth+1)
		}
		return unwrapMsg(inner, depth+1)
	}
	return msg
}

func (b *Bridge) resolveGroupName(jid types.JID) string {
	key := jid.String()
	b.mu.Lock()
	name, ok := b.groupNames[key]
	client := b.client
	b.mu.Unlock()
	if ok && name != "" {
		return name
	}
	if client != nil {
		if info, err := client.GetGroupInfo(context.Background(), jid); err == nil && info.Name != "" {
			b.mu.Lock()
			b.groupNames[key] = info.Name
			b.mu.Unlock()
			return info.Name
		}
	}
	return key
}

func (b *Bridge) handleMessage(evt *events.Message) {
	if b.listener == nil {
		return
	}
	msg := unwrapMsg(evt.Message, 0)
	if msg == nil {
		return
	}

	payload := incomingMessagePayload{
		MsgID:       evt.Info.ID,
		ChatJID:     evt.Info.Chat.String(),
		SenderJID:   evt.Info.Sender.ToNonAD().String(),
		SenderName:  evt.Info.PushName,
		IsGroup:     evt.Info.IsGroup,
		IsFromMe:    evt.Info.IsFromMe,
		TimestampMs: evt.Info.Timestamp.UnixMilli(),
	}
	if payload.SenderName == "" {
		payload.SenderName = "+" + evt.Info.Sender.User
	}
	if evt.Info.IsGroup {
		payload.ChatName = b.resolveGroupName(evt.Info.Chat)
	} else {
		payload.ChatName = payload.SenderName
	}

	switch {
	case msg.GetConversation() != "":
		payload.Text = strings.TrimSpace(msg.GetConversation())
	case msg.GetExtendedTextMessage() != nil:
		payload.Text = strings.TrimSpace(msg.GetExtendedTextMessage().GetText())
	case msg.GetImageMessage() != nil:
		im := msg.GetImageMessage()
		payload.MediaKind = "image"
		payload.Caption = strings.TrimSpace(im.GetCaption())
		payload.MediaMime = im.GetMimetype()
		payload.Text = strings.TrimSpace("[Image] " + payload.Caption)
		payload.MediaPath = b.downloadToCache(evt.Info.ID, ".jpg", im)
	case msg.GetVideoMessage() != nil:
		vm := msg.GetVideoMessage()
		payload.MediaKind = "video"
		payload.Caption = strings.TrimSpace(vm.GetCaption())
		payload.MediaMime = vm.GetMimetype()
		payload.Text = strings.TrimSpace("[Video] " + payload.Caption)
		payload.MediaPath = b.downloadToCache(evt.Info.ID, ".mp4", vm)
	case msg.GetAudioMessage() != nil:
		am := msg.GetAudioMessage()
		payload.MediaKind = "audio"
		payload.PTT = am.GetPTT()
		payload.MediaMime = am.GetMimetype()
		if payload.PTT {
			payload.Text = "[Voice Note]"
		} else {
			payload.Text = "[Audio]"
		}
		payload.MediaPath = b.downloadToCache(evt.Info.ID, ".ogg", am)
	case msg.GetDocumentMessage() != nil:
		dm := msg.GetDocumentMessage()
		payload.MediaKind = "document"
		payload.FileName = dm.GetFileName()
		payload.Caption = strings.TrimSpace(dm.GetCaption())
		payload.MediaMime = dm.GetMimetype()
		ext := filepath.Ext(payload.FileName)
		if ext == "" {
			ext = ".bin"
		}
		payload.Text = strings.TrimSpace("[Document: " + payload.FileName + "] " + payload.Caption)
		payload.MediaPath = b.downloadToCache(evt.Info.ID, ext, dm)
	case msg.GetStickerMessage() != nil:
		payload.Text = "[Sticker]"
	case msg.GetLocationMessage() != nil || msg.GetLiveLocationMessage() != nil:
		payload.Text = "[Location]"
	case msg.GetContactMessage() != nil || msg.GetContactsArrayMessage() != nil:
		payload.Text = "[Contact]"
	case msg.GetPollCreationMessage() != nil || msg.GetPollCreationMessageV3() != nil:
		payload.Text = "[Poll]"
	}

	if payload.Text == "" && payload.MediaPath == "" {
		return
	}
	raw, err := json.Marshal(payload)
	if err == nil {
		b.listener.OnMessage(string(raw))
	}
}

func (b *Bridge) downloadToCache(msgID, ext string, downloadable whatsmeow.DownloadableMessage) string {
	if b.client == nil || b.mediaDir == "" {
		return ""
	}
	data, err := b.client.Download(context.Background(), downloadable)
	if err != nil || len(data) == 0 {
		return ""
	}
	outPath := filepath.Join(b.mediaDir, msgID+ext)
	if err := os.WriteFile(outPath, data, 0o644); err != nil {
		return ""
	}
	return outPath
}

// GetJoinedGroups returns a JSON array of all joined WhatsApp groups.
func (b *Bridge) GetJoinedGroups() (string, error) {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	if c == nil {
		return "", errors.New("not connected")
	}
	groups, err := c.GetJoinedGroups(context.Background())
	if err != nil {
		return "", err
	}
	out := make([]chatTarget, 0, len(groups))
	b.mu.Lock()
	for _, g := range groups {
		jidStr := g.JID.String()
		name := g.Name
		if name == "" {
			name = jidStr
		}
		b.groupNames[jidStr] = name
		out = append(out, chatTarget{JID: jidStr, Name: name})
	}
	b.mu.Unlock()
	raw, err := json.Marshal(out)
	return string(raw), err
}

// GetExistingChats returns a JSON array of self-chat, joined groups, and contacts.
func (b *Bridge) GetExistingChats() (string, error) {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	if c == nil {
		return "", errors.New("not connected")
	}
	out := make([]chatTarget, 0)
	seen := make(map[string]bool)

	if c.Store.ID != nil {
		me := c.Store.ID.ToNonAD()
		seen[me.String()] = true
		out = append(out, chatTarget{JID: me.String(), Name: "Message Yourself (+" + me.User + ")"})
	}
	if groups, err := c.GetJoinedGroups(context.Background()); err == nil {
		for _, g := range groups {
			j := g.JID.String()
			if !seen[j] {
				seen[j] = true
				out = append(out, chatTarget{JID: j, Name: "[Group] " + g.Name})
			}
		}
	}
	if contacts, err := c.Store.Contacts.GetAllContacts(context.Background()); err == nil {
		for jid, info := range contacts {
			j := jid.ToNonAD().String()
			if seen[j] {
				continue
			}
			seen[j] = true
			name := info.FullName
			if name == "" {
				name = info.FirstName
			}
			if name == "" {
				name = info.PushName
			}
			if name == "" {
				name = "+" + jid.User
			}
			out = append(out, chatTarget{JID: j, Name: "[Chat] " + name})
		}
	}
	raw, err := json.Marshal(out)
	return string(raw), err
}

// SendText sends a plain text message to a WhatsApp JID and returns the sent message ID.
func (b *Bridge) SendText(jidStr, text string) (string, error) {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	if c == nil {
		return "", errors.New("not connected")
	}
	jid, err := types.ParseJID(jidStr)
	if err != nil {
		return "", err
	}
	resp, err := c.SendMessage(context.Background(), jid, &waE2E.Message{
		Conversation: proto.String(text),
	})
	if err != nil {
		return "", err
	}
	return resp.ID, nil
}

// SendMedia uploads and sends an image, video, audio, or document from filePath.
func (b *Bridge) SendMedia(jidStr, kind, filePath, caption, mimeType, filename string, ptt bool) (string, error) {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	if c == nil {
		return "", errors.New("not connected")
	}
	jid, err := types.ParseJID(jidStr)
	if err != nil {
		return "", err
	}
	data, err := os.ReadFile(filePath)
	if err != nil {
		return "", err
	}

	var mediaType whatsmeow.MediaType
	switch kind {
	case "image":
		mediaType = whatsmeow.MediaImage
	case "video":
		mediaType = whatsmeow.MediaVideo
	case "audio":
		mediaType = whatsmeow.MediaAudio
	default:
		mediaType = whatsmeow.MediaDocument
	}

	uploaded, err := c.Upload(context.Background(), data, mediaType)
	if err != nil {
		return "", err
	}

	var msg *waE2E.Message
	switch kind {
	case "image":
		msg = &waE2E.Message{
			ImageMessage: &waE2E.ImageMessage{
				URL:           proto.String(uploaded.URL),
				DirectPath:    proto.String(uploaded.DirectPath),
				MediaKey:      uploaded.MediaKey,
				Mimetype:      proto.String(mimeType),
				FileEncSHA256: uploaded.FileEncSHA256,
				FileSHA256:    uploaded.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
				Caption:       proto.String(caption),
			},
		}
	case "video":
		msg = &waE2E.Message{
			VideoMessage: &waE2E.VideoMessage{
				URL:           proto.String(uploaded.URL),
				DirectPath:    proto.String(uploaded.DirectPath),
				MediaKey:      uploaded.MediaKey,
				Mimetype:      proto.String(mimeType),
				FileEncSHA256: uploaded.FileEncSHA256,
				FileSHA256:    uploaded.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
				Caption:       proto.String(caption),
			},
		}
	case "audio":
		msg = &waE2E.Message{
			AudioMessage: &waE2E.AudioMessage{
				URL:           proto.String(uploaded.URL),
				DirectPath:    proto.String(uploaded.DirectPath),
				MediaKey:      uploaded.MediaKey,
				Mimetype:      proto.String(mimeType),
				FileEncSHA256: uploaded.FileEncSHA256,
				FileSHA256:    uploaded.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
				PTT:           proto.Bool(ptt),
			},
		}
	default:
		msg = &waE2E.Message{
			DocumentMessage: &waE2E.DocumentMessage{
				URL:           proto.String(uploaded.URL),
				DirectPath:    proto.String(uploaded.DirectPath),
				MediaKey:      uploaded.MediaKey,
				Mimetype:      proto.String(mimeType),
				FileName:      proto.String(filename),
				FileEncSHA256: uploaded.FileEncSHA256,
				FileSHA256:    uploaded.FileSHA256,
				FileLength:    proto.Uint64(uint64(len(data))),
				Caption:       proto.String(caption),
			},
		}
	}

	resp, err := c.SendMessage(context.Background(), jid, msg)
	if err != nil {
		return "", err
	}
	return resp.ID, nil
}

// SendReaction sends an emoji reaction to a specific message.
func (b *Bridge) SendReaction(chatJidStr, senderJidStr, msgID, emoji string) error {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	if c == nil {
		return errors.New("not connected")
	}
	chatJID, err := types.ParseJID(chatJidStr)
	if err != nil {
		return err
	}
	senderJID, err := types.ParseJID(senderJidStr)
	if err != nil {
		return err
	}
	msg := c.BuildReaction(chatJID, senderJID, msgID, emoji)
	_, err = c.SendMessage(context.Background(), chatJID, msg)
	return err
}

// ExportGroupLinks fetches invite URLs for all admin groups.
func (b *Bridge) ExportGroupLinks() (string, error) {
	b.mu.Lock()
	c := b.client
	b.mu.Unlock()
	if c == nil {
		return "", errors.New("not connected")
	}
	groups, err := c.GetJoinedGroups(context.Background())
	if err != nil {
		return "", err
	}
	res := exportLinksResult{URLs: make([]string, 0)}
	for _, g := range groups {
		link, err := c.GetGroupInviteLink(context.Background(), g.JID, false)
		if err != nil || !strings.HasPrefix(link, "https://") {
			res.Skipped++
			continue
		}
		res.URLs = append(res.URLs, strings.TrimSpace(link))
	}
	_ = time.Now()
	raw, err := json.Marshal(res)
	return string(raw), err
}
