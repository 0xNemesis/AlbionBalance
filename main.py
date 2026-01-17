import discord
from discord import app_commands
from discord.ext import commands
import os
import json
import asyncio
import sqlite3

# --- Configuration ---
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
DB_FILE = "balances.db"

# --- Database Management ---
def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS balances (
            guild_id INTEGER,
            user_id INTEGER,
            balance INTEGER,
            PRIMARY KEY (guild_id, user_id)
        )
    ''')
    conn.commit()
    conn.close()

def get_balance(user_id, guild_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('SELECT balance FROM balances WHERE guild_id = ? AND user_id = ?', (guild_id, user_id))
    result = cursor.fetchone()
    conn.close()
    return result[0] if result else 0

def set_balance(user_id, guild_id, amount):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO balances (guild_id, user_id, balance) 
        VALUES (?, ?, ?) 
        ON CONFLICT(guild_id, user_id) DO UPDATE SET balance = excluded.balance
    ''', (guild_id, user_id, amount))
    conn.commit()
    conn.close()

def add_balance(user_id, guild_id, delta):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO balances (guild_id, user_id, balance) 
        VALUES (?, ?, ?) 
        ON CONFLICT(guild_id, user_id) DO UPDATE SET balance = balance + ?
    ''', (guild_id, user_id, delta, delta))
    conn.commit()
    conn.close()
    return get_balance(user_id, guild_id)

# Initialize database on module load
init_db()

# --- Bot Setup ---
intents = discord.Intents.default()
intents.message_content = True 

# --- Pending Withdrawals (In-Memory) ---
pending_withdrawals = {}

class MyBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await self.tree.sync()
        print(f"Synced slash commands for {self.user}")

bot = MyBot()

@bot.event
async def on_reaction_add(reaction, user):
    if user.bot:
        return
    if str(reaction.emoji) != "✅":
        return
    
    msg_id = reaction.message.id
    if msg_id not in pending_withdrawals:
        return
    
    wd_data = pending_withdrawals[msg_id]
    guild = reaction.message.guild
    
    if guild is None:
        return
        
    # Check if user is the requester or an admin
    is_requester = (user.id == wd_data["user_id"])
    is_admin = user.guild_permissions.administrator
    
    if not is_requester and not is_admin:
        return

    if is_requester:
        wd_data["user_confirmed"] = True
    if is_admin:
        wd_data["admin_confirmed"] = True
        
    # Update Embed status
    embed = reaction.message.embeds[0]
    if wd_data["user_confirmed"] and wd_data["admin_confirmed"]:
        # Process Withdrawal
        current_bal = get_balance(wd_data["user_id"], guild.id)
        if current_bal >= wd_data["amount"]:
            add_balance(wd_data["user_id"], guild.id, -wd_data["amount"])
            
            success_embed = discord.Embed(title="Withdraw Berhasil / Withdrawal Successful", color=discord.Color.green())
            success_embed.description = (
                f"**ID:** {wd_data['user_id']}\n"
                f"**Amount:** {wd_data['amount']} silver\n\n"
                "Withdraw telah diverifikasi oleh Admin dan User.\n"
                "Withdrawal has been verified by Admin and User."
            )
            await reaction.message.edit(embed=success_embed)
            await reaction.message.clear_reactions()
            del pending_withdrawals[msg_id]
        else:
            error_embed = discord.Embed(title="Withdraw Gagal / Withdrawal Failed", color=discord.Color.red())
            error_embed.description = "Saldo tidak cukup saat pemrosesan final. / Insufficient balance during final processing."
            await reaction.message.edit(embed=error_embed)
            await reaction.message.clear_reactions()
            del pending_withdrawals[msg_id]
        return

    # Update pending status message
    user_status = "✅" if wd_data["user_confirmed"] else "⏳"
    admin_status = "✅" if wd_data["admin_confirmed"] else "⏳"
    
    new_desc = (
        f"Menunggu konfirmasi dua pihak / Waiting for dual confirmation:\n"
        f"User: {user_status}\nAdmin: {admin_status}\n\n"
        f"**Amount:** {wd_data['amount']} silver\n\n"
        "🇮🇩 **User:** Tekan ✅ jika silver sudah diterima.\n"
        "🇮🇩 **Admin:** Tekan ✅ untuk verifikasi pengiriman.\n"
        "🇬🇧 **User:** Press ✅ if silver has been received.\n"
        "🇬🇧 **Admin:** Press ✅ to verify the delivery."
    )
    embed.description = new_desc
    await reaction.message.edit(embed=embed)

# --- Slash Commands ---

@bot.tree.command(name="addbalance", description="Add silver to a user (Admin only)")
@app_commands.describe(user="The user to give silver to", amount="Amount of silver")
@app_commands.checks.has_permissions(administrator=True)
async def addbalance(interaction: discord.Interaction, user: discord.User, amount: int):
    if amount <= 0:
        await interaction.response.send_message("Amount must be positive.", ephemeral=True)
        return

    new_balance = add_balance(user.id, interaction.guild_id, amount)
    
    embed = discord.Embed(title="Balance Updated", color=discord.Color.green())
    embed.description = f"Added **{amount} silver** to {user.mention}.\nNew Balance: **{new_balance} silver**"
    await interaction.response.send_message(embed=embed)

@addbalance.error
async def addbalance_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.MissingPermissions):
        await interaction.response.send_message("You need Administrator permissions to use this command.", ephemeral=True)

@bot.tree.command(name="wd", description="Withdraw your silver (Requires Admin verification)")
@app_commands.describe(amount="Amount of silver to withdraw")
async def wd(interaction: discord.Interaction, amount: int):
    if amount <= 0:
        await interaction.response.send_message("Jumlah harus positif. / Amount must be positive.", ephemeral=True)
        return

    current_balance = get_balance(interaction.user.id, interaction.guild_id)
    if current_balance < amount:
        await interaction.response.send_message(
            f"Saldo tidak cukup. / Insufficient funds. ({current_balance} silver)", 
            ephemeral=True
        )
        return

    # Dual Confirmation Embed
    embed = discord.Embed(title="Withdraw Pending", color=discord.Color.orange())
    embed.description = (
        "Menunggu konfirmasi dua pihak / Waiting for dual confirmation:\n"
        "User: ⏳\nAdmin: ⏳\n\n"
        f"**Amount:** {amount} silver\n\n"
        "🇮🇩 **User:** Tekan ✅ jika silver sudah diterima.\n"
        "🇮🇩 **Admin:** Tekan ✅ untuk verifikasi pengiriman.\n"
        "🇬🇧 **User:** Press ✅ if silver has been received.\n"
        "🇬🇧 **Admin:** Press ✅ to verify the delivery."
    )
    
    await interaction.response.send_message(embed=embed)
    message = await interaction.original_response()
    await message.add_reaction("✅")
    
    # Store in memory
    pending_withdrawals[message.id] = {
        "user_id": interaction.user.id,
        "amount": amount,
        "user_confirmed": False,
        "admin_confirmed": False
    }

@bot.tree.command(name="transfer", description="Transfer silver to another user")
@app_commands.describe(user="The user to transfer silver to", amount="Amount of silver to transfer")
async def transfer(interaction: discord.Interaction, user: discord.Member, amount: int):
    # Security checks
    if user.id == interaction.user.id:
        embed = discord.Embed(title="Transfer Gagal / Transfer Failed", color=discord.Color.red())
        embed.description = "Anda tidak bisa mengirim ke diri sendiri. / You cannot transfer to yourself."
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return
        
    if user.bot:
        embed = discord.Embed(title="Transfer Gagal / Transfer Failed", color=discord.Color.red())
        embed.description = "Anda tidak bisa mengirim ke bot. / You cannot transfer to a bot."
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return
        
    if amount <= 0:
        embed = discord.Embed(title="Transfer Gagal / Transfer Failed", color=discord.Color.red())
        embed.description = "Jumlah harus lebih dari 0. / Amount must be greater than 0."
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    guild_id = interaction.guild_id
    sender_id = interaction.user.id
    
    # Check sender balance
    sender_bal = get_balance(sender_id, guild_id)
    if sender_bal < amount:
        embed = discord.Embed(title="Transfer Gagal / Transfer Failed", color=discord.Color.red())
        embed.description = f"Saldo tidak cukup. / Insufficient funds. ({sender_bal} silver)"
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    # Process Transfer
    add_balance(sender_id, guild_id, -amount)
    add_balance(user.id, guild_id, amount)
    
    success_embed = discord.Embed(title="Transfer Berhasil / Transfer Successful", color=discord.Color.green())
    success_embed.description = (
        f"**Dari / From:** {interaction.user.mention}\n"
        f"**Ke / To:** {user.mention}\n"
        f"**Jumlah / Amount:** {amount} silver"
    )
    await interaction.response.send_message(embed=success_embed)

@bot.tree.command(name="balance", description="Check your silver balance")
async def balance(interaction: discord.Interaction):
    bal = get_balance(interaction.user.id, interaction.guild_id)
    embed = discord.Embed(title="Your Balance", color=discord.Color.gold())
    embed.description = f"{interaction.user.mention}, you have **{bal} silver**."
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="lb", description="Show the top 10 users by balance")
async def lb(interaction: discord.Interaction):
    if interaction.guild_id is None:
        return
        
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('SELECT user_id, balance FROM balances WHERE guild_id = ? ORDER BY balance DESC LIMIT 10', (interaction.guild_id,))
    sorted_users = cursor.fetchall()
    conn.close()
    
    if not sorted_users:
        await interaction.response.send_message("No data found for this server.", ephemeral=True)
        return

    embed = discord.Embed(title="🏆 Leaderboard - Top 10", color=discord.Color.purple())
    description = ""
    
    for idx, (user_id, bal) in enumerate(sorted_users, 1):
        if interaction.guild:
            user = interaction.guild.get_member(int(user_id))
            user_name = user.display_name if user else f"<@{user_id}>"
            description += f"**{idx}.** {user_name} : **{bal} silver**\n"
        
    embed.description = description
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="stats", description="Show total silver in the server")
async def stats(interaction: discord.Interaction):
    if interaction.guild_id is None:
        return
        
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('SELECT COUNT(user_id), SUM(balance) FROM balances WHERE guild_id = ?', (interaction.guild_id,))
    count, total = cursor.fetchone()
    conn.close()
    
    total_silver = total if total else 0
    user_count = count if count else 0
    
    embed = discord.Embed(title="Server Stats", color=discord.Color.teal())
    embed.add_field(name="Total Users", value=str(user_count), inline=True)
    embed.add_field(name="Total Silver", value=str(total_silver), inline=True)
    
    await interaction.response.send_message(embed=embed)

@bot.event
async def on_ready():
    if bot.user:
        print(f'Logged in as {bot.user} (ID: {bot.user.id})')
    print('------')

if __name__ == "__main__":
    if not DISCORD_TOKEN:
        print("Error: DISCORD_TOKEN environment variable is not set.")
    else:
        bot.run(DISCORD_TOKEN)
