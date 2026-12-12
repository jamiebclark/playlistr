-- Schema created by Playlistr v0.3 (before multi-provider support); used by test_migration.py.
CREATE TABLE source (
	id INTEGER NOT NULL, 
	name VARCHAR NOT NULL, 
	domain VARCHAR, 
	notes VARCHAR, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE UNIQUE INDEX ix_source_name ON source (name);
CREATE TABLE app_setting (
	"key" VARCHAR NOT NULL, 
	value VARCHAR NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY ("key")
);
CREATE TABLE bestof_list (
	id INTEGER NOT NULL, 
	source_id INTEGER NOT NULL, 
	title VARCHAR NOT NULL, 
	year INTEGER, 
	url VARCHAR NOT NULL, 
	ytm_playlist_id VARCHAR, 
	notes VARCHAR, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(source_id) REFERENCES source (id), 
	UNIQUE (url)
);
CREATE INDEX ix_bestof_list_source_id ON bestof_list (source_id);
CREATE INDEX ix_bestof_list_year ON bestof_list (year);
CREATE TABLE entry (
	id INTEGER NOT NULL, 
	list_id INTEGER NOT NULL, 
	rank INTEGER, 
	artist VARCHAR NOT NULL, 
	album VARCHAR NOT NULL, 
	year_hint INTEGER, 
	status VARCHAR(12) NOT NULL, 
	match_score FLOAT, 
	manual_match BOOLEAN NOT NULL, 
	ytm_browse_id VARCHAR, 
	ytm_audio_playlist_id VARCHAR, 
	ytm_title VARCHAR, 
	ytm_artist VARCHAR, 
	ytm_year VARCHAR, 
	ytm_type VARCHAR, 
	candidates JSON, 
	in_playlist BOOLEAN NOT NULL, 
	note VARCHAR, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(list_id) REFERENCES bestof_list (id)
);
CREATE INDEX ix_entry_status ON entry (status);
CREATE INDEX ix_entry_list_id ON entry (list_id);
CREATE TABLE entry_track (
	id INTEGER NOT NULL, 
	entry_id INTEGER NOT NULL, 
	position INTEGER NOT NULL, 
	video_id VARCHAR NOT NULL, 
	set_video_id VARCHAR, 
	PRIMARY KEY (id), 
	UNIQUE (entry_id, video_id), 
	FOREIGN KEY(entry_id) REFERENCES entry (id)
);
CREATE INDEX ix_entry_track_entry_id ON entry_track (entry_id);
